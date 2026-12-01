"""Background jobs on Postgres (`FOR UPDATE SKIP LOCKED`): no extra broker (ADR-08).

Handlers register with @job_handler("type"). A handler receives a JobContext whose
session is already bound to the job's tenant (RLS applies), and returns a JSON result.
Failures are retried with exponential backoff up to max_attempts.
"""

from __future__ import annotations

import logging
import traceback
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import PasswordResetToken, RefreshToken
from app.core.deps import Principal, get_principal
from app.core.errors import not_found
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse
from app.database import SessionLocal, get_db, set_tenant
from app.platform.models import IdempotencyKey, Job, JobStatus

logger = logging.getLogger("stockmind.jobs")

STALE_LOCK = timedelta(minutes=15)
BASE_BACKOFF_SECONDS = 5


@dataclass
class JobContext:
    job_id: uuid.UUID
    org_id: uuid.UUID | None
    payload: dict[str, Any]
    db: AsyncSession


Handler = Callable[[JobContext], Awaitable[dict[str, Any] | None]]
HANDLERS: dict[str, Handler] = {}


def job_handler(job_type: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        HANDLERS[job_type] = fn
        return fn

    return register


async def enqueue(
    db: AsyncSession,
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    org_id: uuid.UUID | None,
    created_by: uuid.UUID | None = None,
    max_attempts: int = 3,
    run_after: datetime | None = None,
) -> Job:
    """Add a job to the caller's transaction (it becomes visible on commit)."""
    job = Job(
        id=uuid.uuid4(),
        org_id=org_id,
        type=job_type,
        payload=payload or {},
        created_by=created_by,
        max_attempts=max_attempts,
        run_after=run_after or datetime.now(UTC),
    )
    db.add(job)
    return job


async def _claim(session_factory: async_sessionmaker[AsyncSession], worker_id: str) -> Job | None:
    now = datetime.now(UTC)
    async with session_factory() as db:
        job = (
            await db.execute(
                select(Job)
                .where(
                    or_(
                        and_(Job.status == JobStatus.QUEUED, Job.run_after <= now),
                        and_(Job.status == JobStatus.RUNNING, Job.locked_at < now - STALE_LOCK),
                    )
                )
                .order_by(Job.run_after, Job.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if job is None:
            return None
        job.status = JobStatus.RUNNING
        job.attempts += 1
        job.locked_by = worker_id
        job.locked_at = now
        job.started_at = job.started_at or now
        await db.commit()
        return job


async def run_once(
    worker_id: str = "worker",
    session_factory: async_sessionmaker[AsyncSession] = SessionLocal,
) -> uuid.UUID | None:
    """Claim and run at most one job. Returns the job id, or None if the queue is empty."""
    job = await _claim(session_factory, worker_id)
    if job is None:
        return None

    handler = HANDLERS.get(job.type)
    result: dict[str, Any] | None = None
    error: str | None = None
    try:
        if handler is None:
            raise LookupError(f"No handler registered for job type {job.type!r}")
        async with session_factory() as db:
            if job.org_id is not None:
                await set_tenant(db, job.org_id)
            result = await handler(JobContext(job.id, job.org_id, dict(job.payload), db))
            await db.commit()
    except Exception:
        error = traceback.format_exc(limit=5)
        logger.warning(
            "Job %s (%s) attempt %s failed",
            job.id,
            job.type,
            job.attempts,
            extra={"job_id": str(job.id)},
        )

    async with session_factory() as db:
        stored = await db.get(Job, job.id, with_for_update=True)
        assert stored is not None
        now = datetime.now(UTC)
        stored.locked_by = None
        stored.locked_at = None
        if error is None:
            stored.status = JobStatus.SUCCEEDED
            stored.result = result
            stored.progress_pct = 100
            stored.error = None
            stored.finished_at = now
        elif stored.attempts < stored.max_attempts:
            stored.status = JobStatus.QUEUED
            stored.error = error
            stored.run_after = now + timedelta(
                seconds=BASE_BACKOFF_SECONDS * 2 ** (stored.attempts - 1)
            )
        else:
            stored.status = JobStatus.FAILED
            stored.error = error
            stored.finished_at = now
        await db.commit()
    return job.id


# ── Built-in maintenance handlers ─────────────────────────────────────────────


@job_handler("maintenance.cleanup_system")
async def _cleanup_system(ctx: JobContext) -> dict[str, Any]:
    now = datetime.now(UTC)
    refresh = await ctx.db.execute(
        delete(RefreshToken).where(RefreshToken.expires_at < now - timedelta(days=1))
    )
    resets = await ctx.db.execute(
        delete(PasswordResetToken).where(
            or_(PasswordResetToken.expires_at < now, PasswordResetToken.used_at.is_not(None))
        )
    )
    return {"refresh_tokens_deleted": refresh.rowcount, "reset_tokens_deleted": resets.rowcount}


@job_handler("maintenance.cleanup_tenant")
async def _cleanup_tenant(ctx: JobContext) -> dict[str, Any]:
    # RLS limits this DELETE to the job's tenant.
    keys = await ctx.db.execute(
        delete(IdempotencyKey).where(IdempotencyKey.expires_at < datetime.now(UTC))
    )
    return {"idempotency_keys_deleted": keys.rowcount}


# ── API ───────────────────────────────────────────────────────────────────────


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    status: JobStatus
    attempts: int
    max_attempts: int
    progress_pct: int
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


router = APIRouter(prefix="/jobs", tags=["Jobs"])


@router.get(
    "/{job_id}",
    response_model=JobOut,
    responses={c: {"model": ErrorResponse} for c in (401, 404)},
    summary="Job status",
)
async def get_job(
    job_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
) -> JobOut:
    job = (
        await db.execute(select(Job).where(Job.id == job_id, Job.org_id == principal.org_id))
    ).scalar_one_or_none()
    if job is None or (
        job.created_by != principal.user_id and not principal.has(Permission.USERS_MANAGE)
    ):
        raise not_found("Job")
    out = JobOut.model_validate(job)
    if not principal.has(Permission.USERS_MANAGE):
        out.error = "Job failed." if job.error else None  # tracebacks only for admins
    return out
