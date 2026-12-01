"""Main orchestrator for the pure deterministic Digital Twin simulation engine (Phase 1 §9)."""

from __future__ import annotations

import uuid
from datetime import timedelta

from app.engines.twin.day_loop import run_day_loop
from app.engines.twin.hasher import (
    compute_input_hash,
    compute_result_hash,
)
from app.engines.twin.mitigations import generate_mitigations
from app.engines.twin.modifications import apply_modifications
from app.engines.twin.narrative import generate_narrative
from app.engines.twin.types import (
    Assumption,
    ScenarioDefinition,
    SimulationResult,
    SimulationSummary,
    SnapshotData,
    SupplierSimulationResult,
)


def simulate(
    snapshot: SnapshotData,
    scenario: ScenarioDefinition,
    run_id: str | None = None,
    scenario_id: str | None = None,
    mode: str = "deterministic",
    engine_version: str = "twin-1.0.0",
) -> SimulationResult:
    """Execute complete deterministic simulation on a snapshot (§9)."""
    assigned_run_id = run_id or str(uuid.uuid4())
    H = scenario.horizon_days
    start_date = snapshot.start_date
    end_date = start_date + timedelta(days=H - 1)

    # 1. Compute input hash
    scenario_dict = {
        "name": scenario.name,
        "description": scenario.description,
        "horizon_days": scenario.horizon_days,
        "options": {
            "demand_source": scenario.options.demand_source.value,
            "firm_fence_days": scenario.options.firm_fence_days,
            "replenishment_policy": scenario.options.replenishment_policy.value,
            "include_unapproved_pos": scenario.options.include_unapproved_pos,
            "overdue_po_rule": scenario.options.overdue_po_rule,
            "expedite_premium_pct": scenario.options.expedite_premium_pct,
            "delay_penalty_per_order_day": scenario.options.delay_penalty_per_order_day,
            "item_scope": scenario.options.item_scope,
        },
        "modifications": [
            {k: v for k, v in mod.__dict__.items() if v is not None and not k.startswith("_")}
            for mod in scenario.modifications
        ],
    }
    input_hash = compute_input_hash(
        content_hash=snapshot.content_hash,
        scenario_dict=scenario_dict,
        engine_version=engine_version,
    )

    # 2. Apply modifications in composition order
    (
        opening_stocks,
        supply_lines,
        production_orders,
        boms,
        line_capacity_factors,
        price_factors,
        forecast_points,
        mod_warnings,
    ) = apply_modifications(snapshot, scenario)

    # 3. Execute Day Loop
    (
        daily_records,
        item_results,
        order_results,
        events,
        summary_stats,
    ) = run_day_loop(
        snapshot=snapshot,
        scenario=scenario,
        opening_stocks=opening_stocks,
        supply_lines=supply_lines,
        production_orders=production_orders,
        boms=boms,
        line_capacity_factors=line_capacity_factors,
        price_factors=price_factors,
        forecast_points=forecast_points,
        warnings=mod_warnings,
    )

    # 4. Generate Mitigations
    mitigations = generate_mitigations(
        run_id=assigned_run_id,
        snapshot=snapshot,
        scenario=scenario,
        item_results=item_results,
        order_results=order_results,
        budget_limit=summary_stats["budget"]["limit"],
    )

    # 5. Compile Supplier Risk & Summaries (§9.10)
    supplier_results: list[SupplierSimulationResult] = []
    shortage_item_ids = {it.item_id for it in item_results if it.net_requirement.quantity > 1e-6}

    # Count catalogue suppliers per shortage item for single_source flag
    cat_suppliers_per_item: dict[str, set[str]] = {}
    for cat in snapshot.catalogue:
        cat_suppliers_per_item.setdefault(cat.item_id, set()).add(cat.supplier_id)

    delayed_supplier_ids = {
        mod.supplier_id
        for mod in scenario.modifications
        if mod.type.value in ("supplier_delay", "supplier_unavailable") and mod.supplier_id
    }

    for supp_id, supp_name in snapshot.suppliers.items():
        hist = snapshot.supplier_history.get(supp_id)
        open_receipts = sum(
            1
            for line in supply_lines
            if line.supplier_id == supp_id and start_date <= line.expected_date <= end_date
        )

        flags: list[str] = []
        if supp_id in delayed_supplier_ids:
            flags.append("delay_in_scenario")
        if (
            hist
            and hist.delivery_count >= 5
            and hist.on_time_rate is not None
            and hist.on_time_rate < 0.80
        ):
            flags.append("late_history")

        for it_id in shortage_item_ids:
            supps = cat_suppliers_per_item.get(it_id, set())
            if supps == {supp_id}:
                sku = snapshot.items[it_id].sku
                flags.append(f"single_source:{sku}")

        supplier_results.append(
            SupplierSimulationResult(
                supplier_id=supp_id,
                name=supp_name,
                open_receipts_in_horizon=open_receipts,
                on_time_rate=hist.on_time_rate if hist and hist.delivery_count >= 5 else None,
                median_lateness_days=hist.median_lateness_days
                if hist and hist.delivery_count >= 5
                else None,
                history_count=hist.delivery_count if hist else 0,
                risk_flags=sorted(flags),
            )
        )

    # 6. Assumptions (§9.2, §8.8)
    assumptions = [
        Assumption(
            code="DAY1_START",
            text=(
                f"Day 1 = {start_date.isoformat()}. "
                f"Activity after the snapshot on {snapshot.as_of.date().isoformat()} "
                "is not modelled."
            ),
            source="default",
        ),
        Assumption(
            code="POOLED_STOCK",
            text="Stock is pooled across warehouses; transfers assumed instant.",
            source="default",
        ),
    ]
    if scenario.options.replenishment_policy == "none":
        assumptions.append(
            Assumption(
                code="NO_NEW_ORDERS",
                text="Replenishment policy is none; no new purchase orders are simulated.",
                source="default",
            )
        )

    # 7. Narrative
    narrative_text = generate_narrative(
        horizon_days=H,
        earliest_shortage=summary_stats["earliest_shortage"],
        items=item_results,
        orders=order_results,
        mitigations=mitigations,
    )

    summary_obj = SimulationSummary(
        items_simulated=summary_stats["items_simulated"],
        items_with_shortage=summary_stats["items_with_shortage"],
        earliest_shortage=summary_stats["earliest_shortage"],
        total_net_requirement_items=summary_stats["total_net_requirement_items"],
        safety_stock_violation_item_days=summary_stats["safety_stock_violation_item_days"],
        production_orders=summary_stats["production_orders"],
        costs=summary_stats["costs"],
        budget=summary_stats["budget"],
        provenance=summary_stats["provenance"],
    )

    # Construct preliminary result to compute result_hash
    prelim_result_dict = {
        "engine_version": engine_version,
        "input_hash": input_hash,
        "summary": summary_stats,
        "items": [
            {
                "item_id": it.item_id,
                "sku": it.sku,
                "first_shortage_date": it.first_shortage_date.isoformat()
                if it.first_shortage_date
                else None,
                "shortage_days": it.shortage_days,
                "net_requirement_qty": it.net_requirement.quantity,
                "closing_stock_end": it.closing_stock_end,
            }
            for it in item_results
        ],
        "orders": [
            {
                "order_id": o.order_id,
                "number": o.number,
                "delay_days": o.delay_days,
                "units_completed": o.units_completed_in_horizon,
            }
            for o in order_results
        ],
    }
    result_hash = compute_result_hash(prelim_result_dict)

    return SimulationResult(
        run_id=assigned_run_id,
        scenario_id=scenario_id,
        status="succeeded",
        mode=mode,
        engine_version=engine_version,
        input_hash=input_hash,
        result_hash=result_hash,
        snapshot={
            "id": getattr(snapshot, "id", None) or "snap-mem",
            "as_of": snapshot.as_of.isoformat(),
            "start_date": start_date.isoformat(),
            "content_hash": snapshot.content_hash,
        },
        horizon={
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "days": H,
        },
        summary=summary_obj,
        items=item_results,
        production_orders=order_results,
        events=events,
        suppliers=supplier_results,
        mitigations=mitigations,
        assumptions=assumptions,
        warnings=mod_warnings,
        narrative=narrative_text,
        daily_records=daily_records,
    )
