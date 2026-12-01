"""Audit trail: write helper and read API (`audit.read`)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.context import get_context
from app.core.deps import PageParams, Principal, require_permission
from app.core.permissions import Permission
from app.core.schemas import Page
from app.database import get_db
from app.platform.models import AuditLog


async def record_audit(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    action: str,
    entity_type: str,
    entity_id: Any = None,
    user_id: uuid.UUID | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    actor_type: str = "user",
) -> None:
    """Add an audit row to the current transaction (committed with the business change).

    Stamped with `clock.now()`, like the ledger and document histories: the wall clock in
    normal use, the simulated moment while the synthetic history is generated."""
    ctx = get_context()
    db.add(
        AuditLog(
            created_at=clock.now(),
            org_id=org_id,
            user_id=user_id,
            actor_type=actor_type,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            before=before,
            after=after,
            request_id=ctx.get("request_id"),
            ip=ctx.get("client_ip"),
        )
    )


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID | None
    actor_type: str
    action: str
    entity_type: str
    entity_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    request_id: str | None
    ip: str | None
    created_at: datetime


router = APIRouter(prefix="/audit-logs", tags=["Audit"])


@router.get("", response_model=Page[AuditLogOut], summary="List audit log entries")
async def list_audit_logs(
    page: PageParams = Depends(),
    entity_type: str | None = Query(None, max_length=64),
    entity_id: str | None = Query(None, max_length=64),
    action: str | None = Query(None, max_length=64),
    user_id: uuid.UUID | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    principal: Principal = Depends(require_permission(Permission.AUDIT_READ)),
    db: AsyncSession = Depends(get_db),
) -> Page[AuditLogOut]:
    conditions = [AuditLog.org_id == principal.org_id]  # RLS enforces this too
    if entity_type:
        conditions.append(AuditLog.entity_type == entity_type)
    if entity_id:
        conditions.append(AuditLog.entity_id == entity_id)
    if action:
        conditions.append(AuditLog.action == action)
    if user_id:
        conditions.append(AuditLog.user_id == user_id)
    if created_from:
        conditions.append(AuditLog.created_at >= created_from)
    if created_to:
        conditions.append(AuditLog.created_at < created_to)

    total = (
        await db.execute(select(func.count()).select_from(AuditLog).where(*conditions))
    ).scalar_one()
    rows = (
        (
            await db.execute(
                select(AuditLog)
                .where(*conditions)
                .order_by(AuditLog.created_at.desc(), AuditLog.id)
                .offset(page.offset)
                .limit(page.page_size)
            )
        )
        .scalars()
        .all()
    )
    return Page.build([AuditLogOut.model_validate(r) for r in rows], total, page)
