"""Background job handlers for Demand Forecasting (Phase 4, Module C, FR-FCST-10)."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.platform.jobs import JobContext, job_handler

logger = logging.getLogger("stockmind.forecasting.jobs")


@job_handler("forecast_train")
async def handle_forecast_train(ctx: JobContext) -> dict[str, Any]:
    """Execute training run in the background."""
    from app.forecasting.service import execute_forecast_run

    if ctx.org_id is None:
        raise ValueError("forecast_train job requires an org_id")

    payload = ctx.payload
    raw_item_ids = payload.get("item_ids")
    item_ids = [uuid.UUID(x) for x in raw_item_ids] if raw_item_ids is not None else None
    horizon_weeks = int(payload.get("horizon_weeks", 12))
    rebuild_history = bool(payload.get("rebuild_history", False))
    triggered_by_raw = payload.get("triggered_by")
    triggered_by = uuid.UUID(triggered_by_raw) if triggered_by_raw else None

    logger.info(
        "Starting forecast_train job %s for org %s (horizon=%d, rebuild=%s)",
        ctx.job_id,
        ctx.org_id,
        horizon_weeks,
        rebuild_history,
    )

    run = await execute_forecast_run(
        db=ctx.db,
        org_id=ctx.org_id,
        triggered_by=triggered_by,
        item_ids=item_ids,
        horizon_weeks=horizon_weeks,
        rebuild_history=rebuild_history,
        job_id=ctx.job_id,
    )

    return {
        "run_id": str(run.id),
        "status": run.status,
        "horizon_weeks": run.horizon_weeks,
    }
