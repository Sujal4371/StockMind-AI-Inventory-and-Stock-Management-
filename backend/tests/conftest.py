"""Test harness.

- A dedicated database is (re)created per test session and migrated with Alembic: tests
  run on the real schema, including RLS policies, triggers and grants.
- The API under test connects as the non-owner app role, exactly as in production.
- Every test starts from empty tables and an empty Redis DB.

Configure with env vars (defaults suit a local Postgres/Redis):
  TEST_PG_OWNER_URL  postgresql://stockmind:stockmind_dev_pass@localhost:5432
  TEST_DB_NAME       stockmind_test
  TEST_REDIS_URL     redis://localhost:6379/15
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

OWNER_BASE = os.environ.get(
    "TEST_PG_OWNER_URL", "postgresql://stockmind:stockmind_dev_pass@127.0.0.1:5434"
).rstrip("/")
TEST_DB = os.environ.get("TEST_DB_NAME", "stockmind_test")
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")
# Roles are cluster-wide: tests use their own app role so they never touch the dev role.
APP_ROLE = "stockmind_app_test"
APP_ROLE_PASSWORD = "test_app_role_pass_123"
_host_part = OWNER_BASE.split("@", 1)[1]

os.environ.update(
    {
        "APP_ENV": "test",
        "LOG_FORMAT": "console",
        "LOG_LEVEL": "WARNING",
        "SECRET_KEY": "test-secret-key-0123456789-abcdefghijklmnopqrstuvwxyz",
        "DATABASE_MIGRATION_URL": f"postgresql+psycopg://{OWNER_BASE.split('://', 1)[1]}/{TEST_DB}",
        "DATABASE_URL": f"postgresql+asyncpg://{APP_ROLE}:{APP_ROLE_PASSWORD}@{_host_part}/{TEST_DB}",
        "APP_DB_ROLE": APP_ROLE,
        "APP_DB_PASSWORD": APP_ROLE_PASSWORD,
        "REDIS_URL": REDIS_URL,
        "DB_POOL_SIZE": "5",
        "RATE_LIMIT_AUTH_PER_MINUTE": "100000",
        "RATE_LIMIT_REFRESH_PER_MINUTE": "100000",
        "RATE_LIMIT_LOGIN_PER_ACCOUNT": "100000",
        "RATE_LIMIT_API_PER_MINUTE": "100000",
    }
)

import psycopg  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
import redis as redis_sync  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.cli import ensure_app_role, run_migrations  # noqa: E402
from app.config import settings  # noqa: E402

PASSWORD = "Loom-Shuttle-42!"
# Every tenant table references organizations, so TRUNCATE ... CASCADE empties them all
# (including uoms; the global units are restored after each truncate).
TABLES = (
    "audit_logs, idempotency_keys, outbox_messages, jobs, refresh_tokens, "
    "password_reset_tokens, users, organizations"
)
_GLOBAL_UOMS: list[tuple] = []

_fake_redis_server = None
try:
    _r = redis_sync.Redis.from_url(REDIS_URL, socket_timeout=0.2)
    _r.ping()
except Exception:
    try:
        import fakeredis
        import fakeredis.aioredis

        import app.core.redis

        _fake_redis_server = fakeredis.FakeServer()
        app.core.redis.get_redis = lambda: fakeredis.aioredis.FakeRedis(  # type: ignore
            server=_fake_redis_server, decode_responses=True
        )
    except Exception:
        pass


def owner_conn(dbname: str = TEST_DB) -> psycopg.Connection:
    return psycopg.connect(f"{OWNER_BASE}/{dbname}", autocommit=True)


@pytest.fixture(scope="session", autouse=True)
def _database(request: pytest.FixtureRequest) -> None:
    # Pure unit tests (engines, math, algorithms) do not touch database or network
    if all("/unit/" in item.nodeid or "\\unit\\" in item.nodeid for item in request.session.items):
        return
    with owner_conn("postgres") as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    ensure_app_role(settings.DATABASE_MIGRATION_URL, settings.APP_DB_ROLE, APP_ROLE_PASSWORD)
    run_migrations(settings.DATABASE_MIGRATION_URL, configure_logger=False)
    with owner_conn() as conn:
        _GLOBAL_UOMS[:] = conn.execute(
            "SELECT id, code, name, dimension FROM uoms WHERE org_id IS NULL"
        ).fetchall()


@pytest.fixture(autouse=True)
def _clean_state(request: pytest.FixtureRequest, _database: None) -> None:
    if "/unit/" in request.node.nodeid or "\\unit\\" in request.node.nodeid:
        return
    with owner_conn() as conn:
        conn.execute(f"TRUNCATE {TABLES} CASCADE")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO uoms (id, org_id, code, name, dimension) "
                "VALUES (%s, NULL, %s, %s, %s)",
                _GLOBAL_UOMS,
            )
    if _fake_redis_server is not None:
        import fakeredis

        fakeredis.FakeRedis(server=_fake_redis_server).flushall()
    else:
        redis_sync.Redis.from_url(REDIS_URL).flushdb()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[AsyncClient]:
    from app.main import app

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


def make_client(peer_ip: str = "127.0.0.1", raise_app_exceptions: bool = True) -> AsyncClient:
    from app.main import app

    transport = ASGITransport(
        app=app, client=(peer_ip, 50001), raise_app_exceptions=raise_app_exceptions
    )
    return AsyncClient(transport=transport, base_url="http://testserver")


@dataclass
class Session:
    """A signed-in user in body (bearer) mode."""

    user: dict[str, Any]
    org: dict[str, Any]
    access_token: str
    refresh_token: str
    email: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    @property
    def user_id(self) -> str:
        return self.user["id"]

    @property
    def org_id(self) -> str:
        return self.org["id"]


def _session(body: dict[str, Any], email: str) -> Session:
    return Session(
        body["user"], body["organization"], body["access_token"], body["refresh_token"], email
    )


async def register(
    client: AsyncClient,
    org_name: str = "Shree Textiles",
    email: str | None = None,
    password: str = PASSWORD,
) -> Session:
    email = email or f"admin-{uuid.uuid4().hex[:8]}@example.com"
    res = await client.post(
        "/api/v1/auth/register",
        json={
            "organization": {"name": org_name, "industry": "Textiles"},
            "full_name": "Asha Admin",
            "email": email,
            "password": password,
            "token_delivery": "body",
        },
    )
    assert res.status_code == 201, res.text
    return _session(res.json(), email)


async def login(client: AsyncClient, email: str, password: str = PASSWORD) -> Session:
    res = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password, "token_delivery": "body"}
    )
    assert res.status_code == 200, res.text
    return _session(res.json(), email)


async def create_user(
    client: AsyncClient, admin: Session, role: str, email: str | None = None
) -> Session:
    email = email or f"{role}-{uuid.uuid4().hex[:8]}@example.com"
    res = await client.post(
        "/api/v1/users",
        headers=admin.headers,
        json={"email": email, "full_name": f"{role} user", "role": role, "password": PASSWORD},
    )
    assert res.status_code == 201, res.text
    return await login(client, email)


@pytest_asyncio.fixture
async def admin(client: AsyncClient) -> Session:
    return await register(client, "Shree Textiles")


@pytest_asyncio.fixture
async def other_admin(client: AsyncClient) -> Session:
    return await register(client, "Rival Mills")
