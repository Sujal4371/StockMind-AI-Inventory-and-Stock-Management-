"""FastAPI router for Demand Forecasting (Phase 4, Module C, /forecasts)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, require_permission
from app.core.permissions import Permission
from app.database import get_db
from app.forecasting import repository, service
from app.forecasting.schemas import (
    ActiveForecastOut,
    DemandHistoryResponse,
    ForecastRunCreate,
    ForecastRunDetail,
    ForecastRunOut,
    ModelActivateRequest,
    RebuildHistoryResponse,
)
from app.platform.jobs import enqueue

router = APIRouter(prefix="/forecasts", tags=["Forecasting"])


@router.get("/history", response_model=DemandHistoryResponse)
async def get_history(
    item_id: Annotated[uuid.UUID, Query(description="Item ID to get weekly demand history for")],
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DemandHistoryResponse:
    """Retrieve weekly demand history (with stockout censored flags) for an item (FR-FCST-01)."""
    return await service.get_demand_history(
        db=db,
        org_id=principal.org_id,
        item_id=item_id,
    )


@router.post("/rebuild-history", response_model=RebuildHistoryResponse)
async def rebuild_history_endpoint(
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_TRAIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    item_ids: Annotated[list[uuid.UUID] | None, Body()] = None,
) -> RebuildHistoryResponse:
    """Rebuild weekly demand history directly from ledger outflows (FR-FCST-01)."""
    items_count, weeks_count = await service.rebuild_demand_history(
        db=db,
        org_id=principal.org_id,
        item_ids=item_ids,
    )
    return RebuildHistoryResponse(items_processed=items_count, weeks_created=weeks_count)


@router.post(
    "/runs",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=dict[str, Any],
)
async def create_forecast_run_endpoint(
    body: ForecastRunCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_TRAIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    sync: bool = False,
) -> dict[str, Any]:
    """Train or backtest models across items.

    FR-FCST-10: By default enqueues a background job (`forecast_train`) and returns 202 + job_id.
    Pass `sync=true` for immediate synchronous execution in tests or scripts.
    """
    if sync:
        run = await service.execute_forecast_run(
            db=db,
            org_id=principal.org_id,
            triggered_by=principal.user_id,
            item_ids=body.item_ids,
            horizon_weeks=body.horizon_weeks,
            rebuild_history=body.rebuild_history,
        )
        return {
            "status": "completed",
            "run_id": str(run.id),
            "horizon_weeks": run.horizon_weeks,
        }

    job = await enqueue(
        db=db,
        job_type="forecast_train",
        payload={
            "item_ids": [str(x) for x in body.item_ids] if body.item_ids else None,
            "horizon_weeks": body.horizon_weeks,
            "rebuild_history": body.rebuild_history,
            "triggered_by": str(principal.user_id),
        },
        org_id=principal.org_id,
        created_by=principal.user_id,
    )
    await db.commit()
    return {
        "status": "queued",
        "job_id": str(job.id),
        "horizon_weeks": body.horizon_weeks,
    }


@router.get("/runs", response_model=list[ForecastRunOut])
async def list_runs(
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ForecastRunOut]:
    """List historical forecast runs ordered newest first."""
    runs = await repository.list_forecast_runs(
        db=db,
        org_id=principal.org_id,
        limit=limit,
        offset=offset,
    )
    return [ForecastRunOut.model_validate(r) for r in runs]


@router.get("/runs/{run_id}", response_model=ForecastRunDetail)
async def get_run_detail(
    run_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ForecastRunDetail:
    """Get forecast run status and per-item model leaderboard and metrics (FR-FCST-09)."""
    return await service.get_forecast_run_detail(
        db=db,
        org_id=principal.org_id,
        run_id=run_id,
    )


@router.get("/items/{item_id}", response_model=ActiveForecastOut)
async def get_active_item_forecast(
    item_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ActiveForecastOut:
    """Get the active forecast: points, P10/P90, model, tier, metrics (FR-FCST-09, FCST-07)."""
    return await service.get_active_forecast(
        db=db,
        org_id=principal.org_id,
        item_id=item_id,
    )


@router.post("/items/{item_id}/activate", response_model=ActiveForecastOut)
async def activate_model_for_item(
    item_id: uuid.UUID,
    body: ModelActivateRequest,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORECAST_TRAIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ActiveForecastOut:
    """Pin/activate a specific model version for an item (FR-FCST-09, FCST-07)."""
    return await service.activate_model(
        db=db,
        org_id=principal.org_id,
        item_id=item_id,
        model_id=body.model_id,
        actor_id=principal.user_id,
    )
