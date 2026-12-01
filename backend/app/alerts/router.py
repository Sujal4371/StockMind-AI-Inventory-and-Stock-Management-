"""/api/v1/alerts: open alerts with their evidence; acknowledge or resolve."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.models import Alert, AlertRule, AlertSeverity, AlertStatus
from app.core import clock
from app.core.crud import get_owned
from app.core.deps import PageParams, Principal, require_permission
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.platform.audit import record_audit

router = APIRouter(prefix="/alerts", tags=["Alerts"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404)
}
_read = require_permission(Permission.STOCK_READ)


class AlertOut(BaseModel):
    id: uuid.UUID
    rule: AlertRule
    severity: AlertSeverity
    status: AlertStatus
    title: str
    item_id: uuid.UUID | None
    warehouse_id: uuid.UUID | None
    ref_type: str | None
    ref_id: uuid.UUID | None
    evidence: dict[str, Any]
    acknowledged_by: uuid.UUID | None
    acknowledged_at: datetime | None
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


def _out(a: Alert) -> AlertOut:
    return AlertOut(
        id=a.id,
        rule=a.rule,
        severity=a.severity,
        status=a.status,
        title=a.title,
        item_id=a.item_id,
        warehouse_id=a.warehouse_id,
        ref_type=a.ref_type,
        ref_id=a.ref_id,
        evidence=a.evidence,
        acknowledged_by=a.acknowledged_by,
        acknowledged_at=a.acknowledged_at,
        resolved_at=a.resolved_at,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


@router.get("", response_model=Page[AlertOut], responses=_ERRORS, summary="List alerts")
async def list_alerts(
    page: PageParams = Depends(),
    status: list[AlertStatus] | None = Query(None, description="Default: open and acknowledged"),
    rule: list[AlertRule] | None = Query(None),
    item_id: uuid.UUID | None = None,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[AlertOut]:
    conditions: list[Any] = [
        Alert.org_id == principal.org_id,
        Alert.status.in_(status or [AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]),
    ]
    if rule:
        conditions.append(Alert.rule.in_(rule))
    if item_id:
        conditions.append(Alert.item_id == item_id)
    total = (
        await db.execute(select(func.count()).select_from(Alert).where(*conditions))
    ).scalar_one()
    severity_rank = case(
        {AlertSeverity.CRITICAL: 0, AlertSeverity.WARNING: 1}, value=Alert.severity, else_=2
    )
    rows = (
        await db.execute(
            select(Alert)
            .where(*conditions)
            .order_by(severity_rank, Alert.updated_at.desc(), Alert.id)
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).scalars()
    return Page.build([_out(a) for a in rows], total, page)


async def _transition(
    db: AsyncSession, principal: Principal, alert_id: uuid.UUID, to: AlertStatus
) -> AlertOut:
    alert = await get_owned(db, Alert, principal.org_id, alert_id, "Alert", for_update=True)
    if alert.status not in (AlertStatus.RESOLVED, to):
        now = clock.now()
        before = alert.status.value
        alert.status = to
        if to == AlertStatus.ACKNOWLEDGED:
            alert.acknowledged_by = principal.user_id
            alert.acknowledged_at = now
        else:
            alert.resolved_at = now
        alert.updated_at = now
        await record_audit(
            db,
            org_id=principal.org_id,
            user_id=principal.user_id,
            action=f"alert.{'acknowledge' if to == AlertStatus.ACKNOWLEDGED else 'resolve'}",
            entity_type="alert",
            entity_id=alert.id,
            before={"status": before},
            after={"status": to.value},
        )
        await db.commit()
    return _out(alert)


@router.post(
    "/{alert_id}/acknowledge", response_model=AlertOut, responses=_ERRORS, summary="Acknowledge"
)
async def acknowledge_alert(
    alert_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> AlertOut:
    return await _transition(db, principal, alert_id, AlertStatus.ACKNOWLEDGED)


@router.post(
    "/{alert_id}/resolve",
    response_model=AlertOut,
    responses=_ERRORS,
    summary="Dismiss (raised again if the condition still holds at the next check)",
)
async def resolve_alert(
    alert_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> AlertOut:
    return await _transition(db, principal, alert_id, AlertStatus.RESOLVED)
