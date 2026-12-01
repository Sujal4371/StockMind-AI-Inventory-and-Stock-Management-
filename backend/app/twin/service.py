"""Business logic service for Digital Twin simulations (Phase 1 §8.8, §9)."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.engines.twin.engine import simulate
from app.engines.twin.types import (
    DemandSource,
    ModificationType,
    ReplenishmentPolicy,
    ScenarioDefinition,
    ScenarioModification,
    ScenarioOptions,
    SnapshotData,
)
from app.twin.repository import simulation_repo
from app.twin.schemas import (
    ApplyMitigationResponse,
    DailySeriesResponse,
    ScenarioIn,
    ScenarioModificationIn,
    ScenarioOptionsIn,
    SimulationRunRequest,
    SnapshotSummaryResponse,
)
from app.twin.snapshot import build_snapshot


class SimulationService:
    """Orchestrates snapshot building, scenario execution and results retrieval."""

    async def create_snapshot(self, db: AsyncSession, org_id: uuid.UUID) -> SnapshotSummaryResponse:
        snap_data = await build_snapshot(db, org_id)
        # Serialize snapshot data for JSONB storage
        serialized_snap = json_safe_snapshot(snap_data)
        orm_snap = await simulation_repo.create_snapshot(
            db=db,
            org_id=org_id,
            as_of=snap_data.as_of,
            content_hash=snap_data.content_hash,
            item_count=len(snap_data.items),
            order_count=len(snap_data.production_orders),
            snapshot_data=serialized_snap,
        )
        return SnapshotSummaryResponse(
            id=orm_snap.id,
            as_of=orm_snap.as_of,
            content_hash=orm_snap.content_hash,
            item_count=orm_snap.item_count,
            order_count=orm_snap.order_count,
            created_at=orm_snap.created_at,
        )

    async def execute_simulation(
        self, db: AsyncSession, org_id: uuid.UUID, req: SimulationRunRequest
    ) -> dict[str, Any]:
        # 1. Fetch or build snapshot
        snap_data: SnapshotData
        snap_id: uuid.UUID
        if req.snapshot_id:
            orm_snap = await simulation_repo.get_snapshot(db, org_id, req.snapshot_id)
            if not orm_snap:
                raise ValueError(f"Snapshot {req.snapshot_id} not found")
            snap_id = orm_snap.id
            # Reconstruct or build
            snap_data = await build_snapshot(db, org_id, as_of=orm_snap.as_of)
        else:
            snap_data = await build_snapshot(db, org_id)
            serialized_snap = json_safe_snapshot(snap_data)
            orm_snap = await simulation_repo.create_snapshot(
                db=db,
                org_id=org_id,
                as_of=snap_data.as_of,
                content_hash=snap_data.content_hash,
                item_count=len(snap_data.items),
                order_count=len(snap_data.production_orders),
                snapshot_data=serialized_snap,
            )
            snap_id = orm_snap.id

        # 2. Parse scenario
        scen_def: ScenarioDefinition
        scen_id: uuid.UUID | None = req.scenario_id
        if req.scenario_id:
            orm_scen = await simulation_repo.get_scenario(db, org_id, req.scenario_id)
            if not orm_scen:
                raise ValueError(f"Scenario {req.scenario_id} not found")
            scen_def = ScenarioDefinition(
                name=orm_scen.name,
                description=orm_scen.description,
                horizon_days=orm_scen.horizon_days,
                options=ScenarioOptions(
                    demand_source=DemandSource(
                        orm_scen.options.get("demand_source", "orders_plus_forecast")
                    ),
                    firm_fence_days=orm_scen.options.get("firm_fence_days", 14),
                    replenishment_policy=ReplenishmentPolicy(
                        orm_scen.options.get("replenishment_policy", "none")
                    ),
                    include_unapproved_pos=orm_scen.options.get("include_unapproved_pos", False),
                    overdue_po_rule=orm_scen.options.get(
                        "overdue_po_rule", {"mode": "arrive_on_day", "day": 1}
                    ),
                ),
                modifications=[
                    ScenarioModification(
                        type=ModificationType(m["type"]),
                        **{k: v for k, v in m.items() if k != "type"},
                    )
                    for m in orm_scen.modifications
                ],
            )
        elif req.scenario:
            scen_in = req.scenario
            scen_def = ScenarioDefinition(
                name=scen_in.name,
                description=scen_in.description,
                horizon_days=scen_in.horizon_days,
                options=ScenarioOptions(
                    demand_source=DemandSource(scen_in.options.demand_source),
                    firm_fence_days=scen_in.options.firm_fence_days,
                    replenishment_policy=ReplenishmentPolicy(scen_in.options.replenishment_policy),
                    include_unapproved_pos=scen_in.options.include_unapproved_pos,
                    overdue_po_rule=scen_in.options.overdue_po_rule,
                    expedite_premium_pct=scen_in.options.expedite_premium_pct,
                    delay_penalty_per_order_day=scen_in.options.delay_penalty_per_order_day,
                    item_scope=scen_in.options.item_scope,
                ),
                modifications=[
                    ScenarioModification(
                        type=ModificationType(m.type),
                        **{
                            k: v for k, v in m.model_dump().items() if k != "type" and v is not None
                        },
                    )
                    for m in scen_in.modifications
                ],
            )
            if req.save_scenario:
                saved_scen = await simulation_repo.create_scenario(
                    db=db,
                    org_id=org_id,
                    name=scen_in.name,
                    description=scen_in.description,
                    horizon_days=scen_in.horizon_days,
                    options=scen_in.options.model_dump(),
                    modifications=[m.model_dump() for m in scen_in.modifications],
                )
                scen_id = saved_scen.id
        else:
            # Baseline
            scen_def = ScenarioDefinition(name="Baseline", horizon_days=30)

        # 3. Execute pure simulation engine
        assigned_run_id = str(uuid.uuid4())
        sim_result = simulate(
            snapshot=snap_data,
            scenario=scen_def,
            run_id=assigned_run_id,
            scenario_id=str(scen_id) if scen_id else None,
            mode=req.mode,
        )

        # 4. Serialize result dictionary
        result_payload = serialize_simulation_result(sim_result)
        result_payload["run_id"] = assigned_run_id

        # 5. Persist run record
        await simulation_repo.create_run(
            db=db,
            org_id=org_id,
            snapshot_id=snap_id,
            scenario_id=scen_id,
            name=scen_def.name,
            status=sim_result.status,
            mode=sim_result.mode,
            engine_version=sim_result.engine_version,
            input_hash=sim_result.input_hash,
            result_hash=sim_result.result_hash,
            summary=result_payload["summary"],
            result_data=result_payload,
        )

        return result_payload

    async def get_daily_series(
        self, db: AsyncSession, org_id: uuid.UUID, run_id: uuid.UUID, item_id: str | None = None
    ) -> DailySeriesResponse:
        orm_run = await simulation_repo.get_run(db, org_id, run_id)
        if not orm_run:
            raise ValueError(f"Simulation run {run_id} not found")

        daily_data = orm_run.result_data.get("daily_records", {})
        if not daily_data:
            raise ValueError(f"No daily records found for run {run_id}")

        chosen_id = item_id if item_id and item_id in daily_data else list(daily_data.keys())[0]
        recs = daily_data[chosen_id]

        item_meta = next(
            (it for it in orm_run.result_data.get("items", []) if it["item_id"] == chosen_id),
            {"sku": chosen_id},
        )

        return DailySeriesResponse(
            item_id=chosen_id,
            sku=item_meta.get("sku", chosen_id),
            dates=[r["date"] for r in recs],
            opening=[r["opening"] for r in recs],
            receipts=[r["receipts"] for r in recs],
            requested=[r["requested"] for r in recs],
            fulfilled=[r["fulfilled"] for r in recs],
            gap=[r["gap"] for r in recs],
            closing=[r["closing"] for r in recs],
            safety_stock=[r["safety_stock"] for r in recs],
            pab=[r["pab"] for r in recs],
        )

    async def apply_mitigation(
        self, db: AsyncSession, org_id: uuid.UUID, run_id: uuid.UUID, mitigation_id: str
    ) -> ApplyMitigationResponse:
        orm_run = await simulation_repo.get_run(db, org_id, run_id)
        if not orm_run:
            raise ValueError(f"Simulation run {run_id} not found")

        mitigations = orm_run.result_data.get("mitigations", [])
        m = next((mit for mit in mitigations if mit["id"] == mitigation_id), None)
        if not m:
            raise ValueError(f"Mitigation {mitigation_id} not found on run {run_id}")

        # Construct new scenario with mitigation applied
        base_scenario_name = orm_run.name
        # Add virtual PO modification
        new_mod = ScenarioModificationIn(
            type="add_virtual_po",
            supplier_id=m["supplier_id"],
            item_id=m["item_id"],
            quantity=m["quantity"],
            order_day=1,
        )

        existing_mods = [
            ScenarioModificationIn(**mod)
            for mod in orm_run.result_data.get("scenario", {}).get("modifications", [])
        ]

        new_scenario = ScenarioIn(
            name=f"{base_scenario_name} + {m['rule']}",
            description=f"Automated mitigation scenario: {m['description']}",
            horizon_days=orm_run.result_data.get("horizon", {}).get("days", 30),
            options=ScenarioOptionsIn(),
            modifications=existing_mods + [new_mod],
        )

        return ApplyMitigationResponse(scenario=new_scenario)


def json_safe_snapshot(snap: SnapshotData) -> dict[str, Any]:
    return {
        "as_of": snap.as_of.isoformat(),
        "start_date": snap.start_date.isoformat(),
        "content_hash": snap.content_hash,
        "item_count": len(snap.items),
        "order_count": len(snap.production_orders),
    }


def serialize_simulation_result(sim: Any) -> dict[str, Any]:
    return {
        "run_id": sim.run_id,
        "scenario_id": sim.scenario_id,
        "status": sim.status,
        "mode": sim.mode,
        "engine_version": sim.engine_version,
        "input_hash": sim.input_hash,
        "result_hash": sim.result_hash,
        "snapshot": sim.snapshot,
        "horizon": sim.horizon,
        "summary": asdict(sim.summary),
        "items": [
            {
                "item_id": it.item_id,
                "sku": it.sku,
                "name": it.name,
                "uom": it.uom,
                "opening_stock": it.opening_stock,
                "safety_stock": it.safety_stock,
                "reorder_level": it.reorder_level,
                "first_shortage_date": it.first_shortage_date.isoformat()
                if it.first_shortage_date
                else None,
                "shortage_days": it.shortage_days,
                "peak_daily_gap": it.peak_daily_gap,
                "deferred_consumption_total": it.deferred_consumption_total,
                "net_requirement": {
                    "quantity": it.net_requirement.quantity,
                    "first_needed_date": it.net_requirement.first_needed_date.isoformat()
                    if it.net_requirement.first_needed_date
                    else None,
                    "schedule": [
                        {"date": pt.date.isoformat(), "cumulative_qty": pt.cumulative_qty}
                        for pt in it.net_requirement.schedule
                    ],
                    "quantity_incl_safety_stock": it.net_requirement.quantity_incl_safety_stock,
                },
                "safety_stock_violation_days": it.safety_stock_violation_days,
                "closing_stock_end": it.closing_stock_end,
                "provenance": it.provenance,
            }
            for it in sim.items
        ],
        "production_orders": [
            {
                "order_id": o.order_id,
                "number": o.number,
                "item_sku": o.item_sku,
                "quantity": o.quantity,
                "planned_start": o.planned_start.isoformat(),
                "planned_end": o.planned_end.isoformat(),
                "simulated_completion_date": o.simulated_completion_date.isoformat()
                if o.simulated_completion_date
                else None,
                "delay_days": o.delay_days,
                "delay_is_lower_bound": o.delay_is_lower_bound,
                "units_completed_in_horizon": o.units_completed_in_horizon,
                "limiting_factors": [asdict(lf) for lf in o.limiting_factors],
                "is_virtual": o.is_virtual,
            }
            for o in sim.production_orders
        ],
        "events": [
            {
                "day": e.day,
                "date": e.date.isoformat(),
                "type": e.type,
                "item_sku": e.item_sku,
                "quantity": e.quantity,
                "message": e.message,
            }
            for e in sim.events
        ],
        "suppliers": [asdict(s) for s in sim.suppliers],
        "mitigations": [
            {
                "id": m.id,
                "rule": m.rule,
                "label": m.label,
                "description": m.description,
                "item_id": m.item_id,
                "supplier_id": m.supplier_id,
                "quantity": m.quantity,
                "order_date": m.order_date.isoformat(),
                "arrival_date": m.arrival_date.isoformat(),
                "estimated_cost": m.estimated_cost,
                "feasibility": m.feasibility,
                "resolves": m.resolves,
                "verify_with": m.verify_with,
            }
            for m in sim.mitigations
        ],
        "assumptions": [asdict(a) for a in sim.assumptions],
        "warnings": sim.warnings,
        "narrative": sim.narrative,
        "daily_records": {
            item_id: [
                {
                    "day": r.day,
                    "date": r.date.isoformat(),
                    "opening": r.opening,
                    "receipts": r.receipts,
                    "requested": r.requested,
                    "fulfilled": r.fulfilled,
                    "gap": r.gap,
                    "closing": r.closing,
                    "safety_stock": r.safety_stock,
                    "pab": r.pab,
                    "is_below_safety": r.is_below_safety,
                }
                for r in recs
            ]
            for item_id, recs in (sim.daily_records or {}).items()
        },
    }


simulation_service = SimulationService()
