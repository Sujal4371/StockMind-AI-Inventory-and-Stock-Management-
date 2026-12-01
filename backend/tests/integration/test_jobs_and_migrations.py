"""Background jobs (worker skeleton) and migration integrity."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from httpx import AsyncClient
from sqlalchemy import create_engine

from app import models  # noqa: F401  (populate metadata)
from app.cli import ensure_app_role, run_migrations
from app.database import Base, SessionLocal, set_tenant
from app.platform import jobs
from tests.conftest import APP_ROLE, APP_ROLE_PASSWORD, OWNER_BASE, TEST_DB, owner_conn

API = "/api/v1"


async def _enqueue(
    org_id: str | None, job_type: str, created_by: str | None = None, max_attempts: int = 3
) -> uuid.UUID:
    async with SessionLocal() as db:
        if org_id:
            await set_tenant(db, uuid.UUID(org_id))
        job = await jobs.enqueue(
            db,
            job_type,
            {"n": 1},
            org_id=uuid.UUID(org_id) if org_id else None,
            created_by=uuid.UUID(created_by) if created_by else None,
            max_attempts=max_attempts,
        )
        await db.commit()
        return job.id


def _job_row(job_id: uuid.UUID) -> tuple:
    with owner_conn() as conn:
        return conn.execute(
            "SELECT status, attempts, result, error IS NOT NULL FROM jobs WHERE id = %s", (job_id,)
        ).fetchone()


@pytest.fixture
def temp_handlers():
    calls: list[str] = []

    @jobs.job_handler("test.echo")
    async def _echo(ctx: jobs.JobContext) -> dict:
        calls.append(str(ctx.org_id))
        return {"echo": ctx.payload["n"], "org": str(ctx.org_id)}

    @jobs.job_handler("test.fail")
    async def _fail(ctx: jobs.JobContext) -> dict:
        raise ValueError("boom")

    yield calls
    jobs.HANDLERS.pop("test.echo", None)
    jobs.HANDLERS.pop("test.fail", None)


async def test_job_runs_with_tenant_context_and_succeeds(
    client: AsyncClient, admin, temp_handlers
) -> None:
    job_id = await _enqueue(admin.org_id, "test.echo", admin.user_id)
    assert await jobs.run_once("test-worker") == job_id
    status, attempts, result, has_error = _job_row(job_id)
    assert (status, attempts, has_error) == ("succeeded", 1, False)
    assert result == {"echo": 1, "org": admin.org_id}
    assert await jobs.run_once("test-worker") is None  # queue empty

    res = await client.get(f"{API}/jobs/{job_id}", headers=admin.headers)
    assert res.status_code == 200 and res.json()["status"] == "succeeded"


async def test_failing_job_retries_with_backoff_then_fails(
    client: AsyncClient, admin, temp_handlers
) -> None:
    job_id = await _enqueue(admin.org_id, "test.fail", admin.user_id, max_attempts=2)
    await jobs.run_once("w")
    assert _job_row(job_id)[:2] == ("queued", 1)
    assert await jobs.run_once("w") is None  # backoff: not yet due
    with owner_conn() as conn:
        conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (job_id,))
    await jobs.run_once("w")
    status, attempts, _, has_error = _job_row(job_id)
    assert (status, attempts, has_error) == ("failed", 2, True)


async def test_unknown_job_type_fails_cleanly(admin) -> None:
    job_id = await _enqueue(admin.org_id, "does.not.exist", max_attempts=1)
    await jobs.run_once("w")
    assert _job_row(job_id)[0] == "failed"


async def test_stale_running_job_is_reclaimed(admin, temp_handlers) -> None:
    job_id = await _enqueue(admin.org_id, "test.echo")
    with owner_conn() as conn:
        conn.execute(
            "UPDATE jobs SET status = 'running', attempts = 1, "
            "locked_at = now() - interval '1 hour' WHERE id = %s",
            (job_id,),
        )
    assert await jobs.run_once("w2") == job_id
    assert _job_row(job_id)[:2] == ("succeeded", 2)


async def test_job_visibility_is_scoped(
    client: AsyncClient, admin, other_admin, temp_handlers
) -> None:
    job_id = await _enqueue(admin.org_id, "test.echo", admin.user_id)
    assert (
        await client.get(f"{API}/jobs/{job_id}", headers=other_admin.headers)
    ).status_code == 404


async def test_cleanup_jobs_delete_expired_rows(client: AsyncClient, admin) -> None:
    await client.post(
        f"{API}/users",
        headers={**admin.headers, "Idempotency-Key": "cleanup-key-1"},
        json={
            "email": "c@example.com",
            "full_name": "Clean Up",
            "role": "inventory_manager",
            "password": "Loom-Shuttle-42!",
        },
    )
    await client.post(f"{API}/auth/password-reset/request", json={"email": admin.email})
    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        conn.execute("UPDATE idempotency_keys SET expires_at = now() - interval '1 hour'")
        conn.execute("UPDATE password_reset_tokens SET expires_at = now() - interval '1 hour'")

    await _enqueue(None, "maintenance.cleanup_system")
    await _enqueue(admin.org_id, "maintenance.cleanup_tenant")
    await jobs.run_once("w")
    await jobs.run_once("w")
    with owner_conn() as conn:
        results = [r[0] for r in conn.execute("SELECT result FROM jobs ORDER BY created_at")]
    assert results[0]["reset_tokens_deleted"] == 1
    assert results[1]["idempotency_keys_deleted"] == 1


# ── Migrations ────────────────────────────────────────────────────────────────


def test_models_match_migrations() -> None:
    """The ORM models and the Alembic history describe the same schema."""
    engine = create_engine(
        f"{OWNER_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{TEST_DB}"
    )
    with engine.connect() as conn:
        diff = compare_metadata(
            MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata
        )
    engine.dispose()
    assert diff == []


def test_migrations_downgrade_and_upgrade_cleanly() -> None:
    db = f"{TEST_DB}_migrations"
    with psycopg.connect(f"{OWNER_BASE}/postgres", autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{db}"')
    url = f"{OWNER_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{db}"
    try:
        ensure_app_role(url, APP_ROLE, APP_ROLE_PASSWORD)
        run_migrations(url, "head", configure_logger=False)
        run_migrations(url, "base", configure_logger=False)
        with psycopg.connect(f"{OWNER_BASE}/{db}") as conn:
            tables = conn.execute(
                "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename <> 'alembic_version'"
            ).fetchone()[0]
        assert tables == 0
        run_migrations(url, "head", configure_logger=False)
    finally:
        with psycopg.connect(f"{OWNER_BASE}/postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
