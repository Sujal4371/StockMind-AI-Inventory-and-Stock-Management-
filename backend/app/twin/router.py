"""FastAPI router for Digital Twin simulation endpoints (Phase 1 §8.8, §9)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, require_permission
from app.core.permissions import Permission
from app.database import get_db
from app.twin.repository import simulation_repo
from app.twin.schemas import (
    ApplyMitigationResponse,
    DailySeriesResponse,
    ScenarioIn,
    ScenarioResponse,
    SimulationRunRequest,
    SimulationRunSummaryResponse,
    SnapshotSummaryResponse,
)
from app.twin.service import simulation_service

router = APIRouter(prefix="/simulations", tags=["simulations"])


# 1. Snapshots
@router.post(
    "/snapshots",
    response_model=SnapshotSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Build a new operational snapshot",
)
async def create_snapshot_endpoint(
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_RUN))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SnapshotSummaryResponse:
    result = await simulation_service.create_snapshot(db, principal.org_id)
    await db.commit()
    return result


@router.get(
    "/snapshots",
    response_model=list[SnapshotSummaryResponse],
    summary="List operational snapshots",
)
async def list_snapshots_endpoint(
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = 20,
) -> list[SnapshotSummaryResponse]:
    snaps = await simulation_repo.list_snapshots(db, principal.org_id, limit=limit)
    return [
        SnapshotSummaryResponse(
            id=s.id,
            as_of=s.as_of,
            content_hash=s.content_hash,
            item_count=s.item_count,
            order_count=s.order_count,
            created_at=s.created_at,
        )
        for s in snaps
    ]


@router.get(
    "/snapshots/{snapshot_id}",
    response_model=SnapshotSummaryResponse,
    summary="Get snapshot summary",
)
async def get_snapshot_endpoint(
    snapshot_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SnapshotSummaryResponse:
    snap = await simulation_repo.get_snapshot(db, principal.org_id, snapshot_id)
    if not snap:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snapshot not found")
    return SnapshotSummaryResponse(
        id=snap.id,
        as_of=snap.as_of,
        content_hash=snap.content_hash,
        item_count=snap.item_count,
        order_count=snap.order_count,
        created_at=snap.created_at,
    )


# 2. Scenarios
@router.get(
    "/scenarios",
    response_model=list[ScenarioResponse],
    summary="List saved scenarios",
)
async def list_scenarios_endpoint(
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[ScenarioResponse]:
    scenarios = await simulation_repo.list_scenarios(db, principal.org_id)
    return [
        ScenarioResponse(
            id=sc.id,
            name=sc.name,
            description=sc.description,
            horizon_days=sc.horizon_days,
            options=sc.options,
            modifications=sc.modifications,
            created_at=sc.created_at,
            updated_at=sc.updated_at,
        )
        for sc in scenarios
    ]


@router.post(
    "/scenarios",
    response_model=ScenarioResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save a scenario definition",
)
async def save_scenario_endpoint(
    payload: ScenarioIn,
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_SAVE))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ScenarioResponse:
    sc = await simulation_repo.create_scenario(
        db=db,
        org_id=principal.org_id,
        name=payload.name,
        description=payload.description,
        horizon_days=payload.horizon_days,
        options=payload.options.model_dump(),
        modifications=[m.model_dump() for m in payload.modifications],
    )
    await db.commit()
    return ScenarioResponse(
        id=sc.id,
        name=sc.name,
        description=sc.description,
        horizon_days=sc.horizon_days,
        options=sc.options,
        modifications=sc.modifications,
        created_at=sc.created_at,
        updated_at=sc.updated_at,
    )


# 3. Runs
@router.post(
    "/run",
    status_code=status.HTTP_200_OK,
    summary="Run a simulation scenario",
)
async def run_simulation_endpoint(
    payload: SimulationRunRequest,
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_RUN))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    try:
        result = await simulation_service.execute_simulation(db, principal.org_id, payload)
        await db.commit()
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.get(
    "/runs",
    response_model=list[SimulationRunSummaryResponse],
    summary="List simulation run history",
)
async def list_runs_endpoint(
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
    scenario_id: uuid.UUID | None = None,
) -> list[SimulationRunSummaryResponse]:
    runs = await simulation_repo.list_runs(db, principal.org_id, scenario_id=scenario_id)
    return [
        SimulationRunSummaryResponse(
            id=r.id,
            name=r.name,
            status=r.status,
            mode=r.mode,
            created_at=r.created_at,
            completed_at=r.completed_at,
            summary=r.summary,
        )
        for r in runs
    ]


# 4. Run Details & Daily Series (Static paths registered before /{run_id})
@router.get(
    "/{run_id}/daily",
    response_model=DailySeriesResponse,
    summary="Get daily projection series for charts",
)
async def get_daily_series_endpoint(
    run_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
    item_id: str | None = Query(None, description="Item ID or SKU to fetch series for"),
) -> DailySeriesResponse:
    try:
        return await simulation_service.get_daily_series(db, principal.org_id, run_id, item_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.post(
    "/{run_id}/mitigations/{mitigation_id}/apply",
    response_model=ApplyMitigationResponse,
    summary="Apply recommended mitigation to scenario",
)
async def apply_mitigation_endpoint(
    run_id: uuid.UUID,
    mitigation_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_RUN))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApplyMitigationResponse:
    try:
        return await simulation_service.apply_mitigation(
            db, principal.org_id, run_id, mitigation_id
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.get(
    "/{run_id}",
    summary="Get simulation run detail and results",
)
async def get_run_endpoint(
    run_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(Permission.SIM_READ))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    run = await simulation_repo.get_run(db, principal.org_id, run_id)
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Simulation run not found"
        )
    return run.result_data
