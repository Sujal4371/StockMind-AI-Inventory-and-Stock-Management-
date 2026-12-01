"""Small helpers shared by the business modules: tenant-scoped lookups, optimistic
concurrency, field-level validation errors, the organisation's local date, and retrying a
unit of work after a deadlock."""

from __future__ import annotations

import asyncio
import logging
import random
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Organization
from app.core.errors import AppError, not_found

logger = logging.getLogger("stockmind.crud")
T = TypeVar("T")

RETRYABLE_SQLSTATES = {"40P01", "40001"}  # deadlock_detected, serialization_failure


async def get_owned(
    db: AsyncSession,
    model: type[T],
    org_id: uuid.UUID,
    obj_id: uuid.UUID,
    entity: str,
    *,
    for_update: bool = False,
) -> T:
    """Load a tenant's row by id, or 404 (also for other tenants' ids: no existence leak)."""
    stmt = select(model).where(model.id == obj_id, model.org_id == org_id)  # type: ignore[attr-defined]
    if for_update:
        stmt = stmt.with_for_update()
    obj = (await db.execute(stmt)).scalar_one_or_none()
    if obj is None:
        raise not_found(entity)
    return obj


def check_version(obj: Any, version: int, entity: str) -> None:
    if obj.version != version:
        raise AppError(
            409,
            "VERSION_CONFLICT",
            f"This {entity} was changed by someone else. Reload and retry.",
            {"current_version": obj.version},
        )


def field_error(loc: Sequence[str | int], msg: str, code: str = "VALIDATION_ERROR") -> AppError:
    """A 400 in the same shape as request validation errors, for checks done in services."""
    return AppError(
        400,
        code,
        msg,
        {"errors": [{"loc": ["body", *[str(p) for p in loc]], "msg": msg, "type": "value_error"}]},
    )


async def org_timezone(db: AsyncSession, org_id: uuid.UUID) -> ZoneInfo:
    org = await db.get(Organization, org_id)
    tz = (org.settings or {}).get("timezone") if org else None
    try:
        return ZoneInfo(tz or "Asia/Kolkata")
    except Exception:
        return ZoneInfo("Asia/Kolkata")


async def org_today(db: AsyncSession, org_id: uuid.UUID) -> date:
    return datetime.now(await org_timezone(db, org_id)).date()


def sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


async def run_with_retry(
    db: AsyncSession, work: Callable[[], Awaitable[T]], *, attempts: int = 3
) -> T:
    """Run a unit of work that commits itself; on deadlock or serialization failure, roll back
    and run it again (up to `attempts` times, with jitter). Phase 1 §7.5."""
    for attempt in range(1, attempts + 1):
        try:
            return await work()
        except DBAPIError as exc:
            if sqlstate(exc) not in RETRYABLE_SQLSTATES or attempt == attempts:
                raise
            await db.rollback()
            logger.warning("Retrying after %s (attempt %s)", sqlstate(exc), attempt)
            await asyncio.sleep(random.uniform(0.01, 0.05) * attempt)
    raise AssertionError("unreachable")
