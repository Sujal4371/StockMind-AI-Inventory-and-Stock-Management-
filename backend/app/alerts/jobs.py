"""Periodic alert checks run by the worker.

PO_OVERDUE depends on the calendar (a PO becomes overdue at midnight without anything being
posted), so besides being re-checked after receipts and date changes it is re-evaluated by
this job, queued per tenant with `python -m app.cli enqueue-alert-checks` (e.g. hourly cron).
"""

from __future__ import annotations

from typing import Any

from app.alerts.service import evaluate_po_overdue
from app.core.crud import org_today
from app.platform.jobs import JobContext, job_handler


@job_handler("alerts.po_overdue")
async def po_overdue(ctx: JobContext) -> dict[str, Any]:
    if ctx.org_id is None:
        raise ValueError("alerts.po_overdue runs per tenant")
    today = await org_today(ctx.db, ctx.org_id)
    counts = await evaluate_po_overdue(ctx.db, ctx.org_id, today)
    return {"today": today.isoformat(), **counts}
