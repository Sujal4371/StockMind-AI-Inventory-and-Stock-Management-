"""Deterministic rule-based mitigations engine (Phase 1 §9.11)."""

from __future__ import annotations

from datetime import date, timedelta

from app.engines.twin.types import (
    ItemSimulationResult,
    MitigationResult,
    OrderSimulationResult,
    ScenarioDefinition,
    SnapshotData,
    SupplierCatalogueSnapshot,
)


def generate_mitigations(
    run_id: str,
    snapshot: SnapshotData,
    scenario: ScenarioDefinition,
    item_results: list[ItemSimulationResult],
    order_results: list[OrderSimulationResult],
    budget_limit: float | None = None,
) -> list[MitigationResult]:
    """Generate deterministic heuristic mitigation recommendations (Phase 1 §9.11)."""
    mitigations: list[MitigationResult] = []
    counter = 1
    start_date = snapshot.start_date

    # Find budget limit from scenario if not passed
    if budget_limit is None:
        for mod in scenario.modifications:
            if mod.type.value == "budget_limit" and mod.amount is not None:
                budget_limit = float(mod.amount)

    budget_spent = 0.0

    # 1. M1 / M2 for items with net requirement > 0
    # Sort items by: highest impacted order priority, then earliest needed date, then SKU
    shortage_items = [item for item in item_results if item.net_requirement.quantity > 1e-6]

    def _item_priority_key(item: ItemSimulationResult) -> tuple[int, date, str]:
        # Find earliest order needing this item
        min_prio = 99
        for o in order_results:
            if any(lf.item_sku == item.sku for lf in o.limiting_factors):
                min_prio = min(min_prio, 1)  # impacted
        fnd = item.net_requirement.first_needed_date or (start_date + timedelta(days=999))
        return (min_prio, fnd, item.sku)

    sorted_shortage_items = sorted(shortage_items, key=_item_priority_key)

    for item in sorted_shortage_items:
        net_qty = item.net_requirement.quantity
        first_needed_dt = item.net_requirement.first_needed_date or start_date

        # Look up catalogue suppliers
        cat_entries = [c for c in snapshot.catalogue if c.item_id == item.item_id]
        if not cat_entries:
            continue

        candidate_options: list[
            tuple[bool, float, int, str, SupplierCatalogueSnapshot, float, date, date]
        ] = []

        for cat in cat_entries:
            # Round up to MOQ and order multiple
            moq = cat.min_order_qty or 1.0
            mult = cat.order_multiple or 1.0
            q = max(net_qty, moq)
            if mult > 1e-6:
                remainder = (q - moq) % mult
                if remainder > 1e-6:
                    q += mult - remainder

            arr_dt = start_date + timedelta(days=cat.lead_time_days)
            lead_time_ok = arr_dt <= first_needed_dt

            # Order by date
            needed_day_idx = (first_needed_dt - start_date).days + 1
            order_by_day = max(1, needed_day_idx - cat.lead_time_days)
            order_date = start_date + timedelta(days=order_by_day - 1)

            cost = q * cat.unit_price

            # Ranking: (arrives <= first needed date DESC, lowest cost ASC,
            # shortest lead time ASC, supplier ID ASC)
            candidate_options.append(
                (
                    lead_time_ok,
                    cost,
                    cat.lead_time_days,
                    cat.supplier_id,
                    cat,
                    q,
                    order_date,
                    arr_dt,
                )
            )

        # Sort candidate options
        candidate_options.sort(
            key=lambda x: (
                not x[0],  # True (lead_time_ok) first
                x[1],  # lowest cost
                x[2],  # shortest lead time
                x[3],  # supplier_id
            )
        )

        chosen = candidate_options[0]
        lead_time_ok, est_cost, lt_days, supp_id, cat, order_qty, ord_dt, arr_dt = chosen
        supp_name = snapshot.suppliers.get(supp_id, supp_id)

        within_budget = True
        if budget_limit is not None:
            if budget_spent + est_cost > budget_limit:
                within_budget = False
            else:
                budget_spent += est_cost

        m_id = f"m{counter}"
        counter += 1

        if lead_time_ok:
            rule_name = "M1_ORDER_NOW"
            desc = (
                f"Order {order_qty:.2f} {item.uom} {item.sku} from {supp_name} "
                f"(lead time {lt_days} d) by {ord_dt.isoformat()} to arrive {arr_dt.isoformat()}."
            )
        else:
            rule_name = "M2_PARTIAL_COVER"
            desc = (
                f"Order {order_qty:.2f} {item.uom} {item.sku} from {supp_name} "
                f"(lead time {lt_days} d). Earliest arrival is {arr_dt.isoformat()}, "
                f"leaving an unavoidable shortage from {first_needed_dt.isoformat()} "
                f"to {(arr_dt - timedelta(days=1)).isoformat()}."
            )

        mitigations.append(
            MitigationResult(
                id=m_id,
                rule=rule_name,
                label="RECOMMENDED",
                description=desc,
                item_id=item.item_id,
                supplier_id=supp_id,
                quantity=round(order_qty, 4),
                order_date=ord_dt,
                arrival_date=arr_dt,
                estimated_cost=round(est_cost, 2),
                feasibility={
                    "lead_time_ok": lead_time_ok,
                    "moq_ok": order_qty >= (cat.min_order_qty or 1.0),
                    "capacity_ok": True,
                    "within_budget": within_budget,
                },
                resolves=[f"shortage:{item.sku}"],
                verify_with=f"/simulations/{run_id}/mitigations/{m_id}/apply",
            )
        )

    # 2. M5 Capacity for orders limited by capacity
    for o in order_results:
        cap_lfs = [lf for lf in o.limiting_factors if lf.type == "capacity" and lf.blocked_days > 0]
        for lf in cap_lfs:
            m_id = f"m{counter}"
            counter += 1
            desc = (
                f"Add overtime/capacity on {lf.line_name or 'line'} for order {o.number} "
                f"to recover {lf.blocked_days} day(s) lost to line capacity limit."
            )
            mitigations.append(
                MitigationResult(
                    id=m_id,
                    rule="M5_CAPACITY",
                    label="RECOMMENDED",
                    description=desc,
                    item_id=o.item_sku,
                    supplier_id=None,
                    quantity=round(float(lf.blocked_days), 2),
                    order_date=start_date,
                    arrival_date=start_date,
                    estimated_cost=0.0,
                    feasibility={
                        "lead_time_ok": True,
                        "moq_ok": True,
                        "capacity_ok": True,
                        "within_budget": True,
                    },
                    resolves=[f"capacity_delay:{o.number}"],
                    verify_with=f"/simulations/{run_id}/mitigations/{m_id}/apply",
                )
            )

    return mitigations
