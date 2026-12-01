"""Database repository for Digital Twin simulation entities (Phase 1 §8.8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.twin.models import SimulationRun, SimulationScenario, SimulationSnapshot


class SimulationRepository:
    """Async repository for snapshots, scenarios and simulation runs."""

    async def create_snapshot(
        self,
        db: AsyncSession,
        org_id: uuid.UUID,
        as_of: datetime,
        content_hash: str,
        item_count: int,
        order_count: int,
        snapshot_data: dict[str, Any],
    ) -> SimulationSnapshot:
        snap = SimulationSnapshot(
            org_id=org_id,
            as_of=as_of,
            content_hash=content_hash,
            item_count=item_count,
            order_count=order_count,
            snapshot_data=snapshot_data,
        )
        db.add(snap)
        await db.flush()
        return snap

    async def get_snapshot(
        self, db: AsyncSession, org_id: uuid.UUID, snapshot_id: uuid.UUID
    ) -> SimulationSnapshot | None:
        stmt = select(SimulationSnapshot).where(
            SimulationSnapshot.id == snapshot_id,
            SimulationSnapshot.org_id == org_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_snapshots(
        self, db: AsyncSession, org_id: uuid.UUID, limit: int = 20
    ) -> list[SimulationSnapshot]:
        stmt = (
            select(SimulationSnapshot)
            .where(SimulationSnapshot.org_id == org_id)
            .order_by(desc(SimulationSnapshot.created_at))
            .limit(limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def create_scenario(
        self,
        db: AsyncSession,
        org_id: uuid.UUID,
        name: str,
        description: str | None,
        horizon_days: int,
        options: dict[str, Any],
        modifications: list[dict[str, Any]],
    ) -> SimulationScenario:
        scen = SimulationScenario(
            org_id=org_id,
            name=name,
            description=description,
            horizon_days=horizon_days,
            options=options,
            modifications=modifications,
        )
        db.add(scen)
        await db.flush()
        return scen

    async def get_scenario(
        self, db: AsyncSession, org_id: uuid.UUID, scenario_id: uuid.UUID
    ) -> SimulationScenario | None:
        stmt = select(SimulationScenario).where(
            SimulationScenario.id == scenario_id,
            SimulationScenario.org_id == org_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_scenarios(
        self, db: AsyncSession, org_id: uuid.UUID, limit: int = 50
    ) -> list[SimulationScenario]:
        stmt = (
            select(SimulationScenario)
            .where(SimulationScenario.org_id == org_id)
            .order_by(desc(SimulationScenario.updated_at))
            .limit(limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def create_run(
        self,
        db: AsyncSession,
        org_id: uuid.UUID,
        snapshot_id: uuid.UUID,
        scenario_id: uuid.UUID | None,
        name: str,
        status: str,
        mode: str,
        engine_version: str,
        input_hash: str,
        result_hash: str,
        summary: dict[str, Any],
        result_data: dict[str, Any],
    ) -> SimulationRun:
        run = SimulationRun(
            org_id=org_id,
            snapshot_id=snapshot_id,
            scenario_id=scenario_id,
            name=name,
            status=status,
            mode=mode,
            engine_version=engine_version,
            input_hash=input_hash,
            result_hash=result_hash,
            summary=summary,
            result_data=result_data,
            completed_at=datetime.now(UTC),
        )
        db.add(run)
        await db.flush()
        return run

    async def get_run(
        self, db: AsyncSession, org_id: uuid.UUID, run_id: uuid.UUID
    ) -> SimulationRun | None:
        stmt = select(SimulationRun).where(
            SimulationRun.id == run_id,
            SimulationRun.org_id == org_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_runs(
        self,
        db: AsyncSession,
        org_id: uuid.UUID,
        scenario_id: uuid.UUID | None = None,
        limit: int = 50,
    ) -> list[SimulationRun]:
        stmt = select(SimulationRun).where(SimulationRun.org_id == org_id)
        if scenario_id:
            stmt = stmt.where(SimulationRun.scenario_id == scenario_id)
        stmt = stmt.order_by(desc(SimulationRun.created_at)).limit(limit)
        return list((await db.execute(stmt)).scalars().all())


simulation_repo = SimulationRepository()
