"""Pure deterministic discrete-time day loop simulation engine (Phase 1 §9.5)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.engines.twin.net_requirement import calculate_net_requirement
from app.engines.twin.types import (
    BOMSnapshot,
    DailyItemRecord,
    DemandSource,
    ItemSimulationResult,
    OrderLimitingFactor,
    OrderSimulationResult,
    ProductionOrderSnapshot,
    ReplenishmentPolicy,
    ScenarioDefinition,
    SimulationEvent,
    SnapshotData,
    SupplyLineSnapshot,
)


def run_day_loop(
    snapshot: SnapshotData,
    scenario: ScenarioDefinition,
    opening_stocks: dict[str, float],
    supply_lines: list[SupplyLineSnapshot],
    production_orders: list[ProductionOrderSnapshot],
    boms: dict[str, BOMSnapshot],
    line_capacity_factors: dict[str, list[float]],
    price_factors: dict[str, float],
    forecast_points: dict[str, dict[str, float]],
    warnings: list[str],
) -> tuple[
    dict[str, list[DailyItemRecord]],
    list[ItemSimulationResult],
    list[OrderSimulationResult],
    list[SimulationEvent],
    dict[str, Any],  # summary costs & counts
]:
    """Execute the deterministic discrete-time day loop (Phase 1 §9.5)."""
    H = scenario.horizon_days
    start_date = snapshot.start_date
    dates = [start_date + timedelta(days=d - 1) for d in range(1, H + 1)]

    # Item trackers
    # resv[order_id, c]: stock ring-fenced for order o
    resv: dict[tuple[str, str], float] = {}
    total_resv_per_item: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}
    for o in production_orders:
        for c, r_qty in o.reserved_materials.items():
            qty_f = float(r_qty)
            resv[(o.order_id, c)] = qty_f
            total_resv_per_item[c] = total_resv_per_item.get(c, 0.0) + qty_f

    # free[i] = unreserved stock: physical opening S_i(0) - sum over o of resv[o, i] (§9.5)
    free: dict[str, float] = {
        item_id: max(
            0.0,
            float(opening_stocks.get(item_id, 0.0)) - total_resv_per_item.get(item_id, 0.0),
        )
        for item_id in snapshot.items
    }

    # Sort production orders by (priority ASC, b_o ASC, a_o ASC, number ASC, order_id ASC)
    def _order_sort_key(o: ProductionOrderSnapshot) -> tuple[int, int, int, str, str]:
        a_o = max(1, (o.planned_start_date - start_date).days + 1)
        b_o = (o.planned_end_date - start_date).days + 1
        return (o.priority, b_o, a_o, o.number, o.order_id)

    sorted_orders = sorted(production_orders, key=_order_sort_key)

    # Precalculate planned cumulative output P_o(d) and line working days
    order_a_o: dict[str, int] = {}
    order_b_o: dict[str, int] = {}
    order_w_o: dict[str, int] = {}
    order_plan: dict[str, list[float]] = {}  # order_id -> [P_o(0), P_o(1), ... P_o(H)]

    for o in sorted_orders:
        a_o = max(1, (o.planned_start_date - start_date).days + 1)
        b_o = (o.planned_end_date - start_date).days + 1
        order_a_o[o.order_id] = a_o
        order_b_o[o.order_id] = b_o

        line = snapshot.production_lines.get(o.production_line_id)
        working_days = line.working_days if line else [0, 1, 2, 3, 4, 5]
        holidays = set(line.holidays) if line else set()

        # Count working days in planned window
        w_total = 0
        w_cum: list[int] = [0] * (H + 1)
        for d in range(1, H + 1):
            dt = dates[d - 1]
            is_work = dt.weekday() in working_days and dt not in holidays
            if a_o <= d <= b_o and is_work:
                w_total += 1
            w_cum[d] = w_total

        order_w_o[o.order_id] = w_total
        p_series: list[float] = [0.0] * (H + 1)
        for d in range(1, H + 1):
            if w_total == 0:
                p_series[d] = o.remaining_qty  # window already past, already late
            else:
                if d <= b_o:
                    p_series[d] = o.remaining_qty * (w_cum[d] / w_total)
                else:
                    p_series[d] = o.remaining_qty
        order_plan[o.order_id] = p_series

    # Calculate independent demand D_i(d)
    # Using forecast netting beyond firm fence (§9.4)
    independent_demand: dict[str, list[float]] = {
        item_id: [0.0] * (H + 1) for item_id in snapshot.items
    }
    gross_requirements: dict[str, list[float]] = {
        item_id: [0.0] * (H + 1) for item_id in snapshot.items
    }

    # Gross dependent requirements from planned P_o(d)
    for o in sorted_orders:
        bom = boms.get(o.output_item_id)
        if not bom:
            continue
        prev_p = 0.0
        for d in range(1, H + 1):
            curr_p = order_plan[o.order_id][d]
            delta_p = curr_p - prev_p
            prev_p = curr_p
            if delta_p > 1e-6:
                for comp in bom.components:
                    needed = delta_p * comp.per_unit_need
                    gross_requirements[comp.component_item_id][d] += needed

    # Add forecast beyond firm fence if requested (§9.4)
    if scenario.options.demand_source == DemandSource.ORDERS_PLUS_FORECAST:
        fence = scenario.options.firm_fence_days
        # Group days by ISO week
        week_days: dict[str, list[int]] = {}
        for d in range(1, H + 1):
            if d > fence:
                dt = dates[d - 1]
                if dt.weekday() in snapshot.org_working_days and dt not in snapshot.org_holidays:
                    iso_yr, iso_wk, _ = dt.isocalendar()
                    wk_key = f"{iso_yr}-W{iso_wk:02d}"
                    week_days.setdefault(wk_key, []).append(d)

        for item_id, wk_pts in forecast_points.items():
            for wk_key, f_w in wk_pts.items():
                w_days = week_days.get(wk_key, [])
                if not w_days:
                    continue
                # firm_w = planned dependent requirement of i in week w
                firm_w = sum(gross_requirements[item_id][d] for d in w_days)
                extra_w = max(0.0, f_w - firm_w)
                if extra_w > 1e-6:
                    per_day = extra_w / len(w_days)
                    for d in w_days:
                        independent_demand[item_id][d] += per_day
                        gross_requirements[item_id][d] += per_day

    # Sort supply lines by (expected_date, po_number, line_id)
    sorted_supply = sorted(
        supply_lines,
        key=lambda s: (s.expected_date, s.po_number, s.line_id),
    )
    supply_by_date: dict[date, list[SupplyLineSnapshot]] = {}
    for s in sorted_supply:
        supply_by_date.setdefault(s.expected_date, []).append(s)

    # Order tracking state
    order_x: dict[str, float] = {o.order_id: 0.0 for o in sorted_orders}
    order_completion_day: dict[str, int | None] = {o.order_id: None for o in sorted_orders}
    order_limiting_factors: dict[str, list[OrderLimitingFactor]] = {
        o.order_id: [] for o in sorted_orders
    }

    # Item daily records collector
    daily_records: dict[str, list[DailyItemRecord]] = {item_id: [] for item_id in snapshot.items}
    daily_receipts_by_item: dict[str, list[float]] = {
        item_id: [0.0] * H for item_id in snapshot.items
    }
    daily_gross_by_item: dict[str, list[float]] = {
        item_id: [gross_requirements[item_id][d] for d in range(1, H + 1)]
        for item_id in snapshot.items
    }

    events: list[SimulationEvent] = []
    item_backlog: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}

    # Budget tracking for replenishment policy (§9.8)
    simulated_replenishment_orders: list[SupplyLineSnapshot] = []
    budget_limit_val: float | None = None
    budget_include_committed = False
    for mod in scenario.modifications:
        if mod.type.value == "budget_limit" and mod.amount is not None:
            budget_limit_val = float(mod.amount)
            budget_include_committed = mod.include_committed

    committed_receipts_value = 0.0
    for line in supply_lines:
        if not line.is_virtual and dates[0] <= line.expected_date <= dates[-1]:
            # Apply price factor if any
            p_factor = price_factors.get(line.item_id, price_factors.get(line.supplier_id, 1.0))
            committed_receipts_value += line.open_qty * line.unit_price * p_factor

    budget_used = committed_receipts_value if budget_include_committed else 0.0
    budget_blocked_count = 0

    # MAIN DAY LOOP d = 1..H
    for d in range(1, H + 1):
        curr_date = dates[d - 1]
        opening_day_free = dict(free)

        # 1. Receipts (start of day)
        day_receipts: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}
        for line in supply_by_date.get(curr_date, []):
            free[line.item_id] += line.open_qty
            day_receipts[line.item_id] += line.open_qty
            daily_receipts_by_item[line.item_id][d - 1] += line.open_qty
            events.append(
                SimulationEvent(
                    day=d,
                    date=curr_date,
                    type="po_receipt",
                    item_sku=snapshot.items[line.item_id].sku
                    if line.item_id in snapshot.items
                    else None,
                    quantity=line.open_qty,
                    message=f"Receipt of {line.open_qty} on PO {line.po_number}",
                )
            )

        # 2. Production, on each line's working days only
        cap_left: dict[str, float] = {}
        for lid, line_snap in snapshot.production_lines.items():
            is_work = (
                curr_date.weekday() in line_snap.working_days
                and curr_date not in line_snap.holidays
            )
            if is_work:
                c_factor = line_capacity_factors.get(lid, [1.0] * (H + 1))[d]
                cap_left[lid] = line_snap.capacity_per_day * c_factor
            else:
                cap_left[lid] = 0.0

        day_requested: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}
        day_fulfilled: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}
        day_gap: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}
        day_output: dict[str, float] = {item_id: 0.0 for item_id in snapshot.items}

        for o in sorted_orders:
            a_o = order_a_o[o.order_id]
            line_snap = snapshot.production_lines.get(o.production_line_id)
            is_line_working = (
                line_snap is not None
                and curr_date.weekday() in line_snap.working_days
                and curr_date not in line_snap.holidays
            )

            if d < a_o or not is_line_working:
                continue

            target_catchup = max(0.0, order_plan[o.order_id][d] - order_x[o.order_id])
            if target_catchup <= 1e-6:
                continue

            u = min(target_catchup, cap_left.get(o.production_line_id, 0.0))

            bom = boms.get(o.output_item_id)
            if not bom or not bom.components:
                # No material constraints
                x = u
            else:
                component_caps: list[float] = []
                for comp in bom.components:
                    c_id = comp.component_item_id
                    n_c = comp.per_unit_need
                    avail_c = free.get(c_id, 0.0) + resv.get((o.order_id, c_id), 0.0)
                    req_qty = u * n_c
                    day_requested[c_id] += req_qty
                    gap_c = max(0.0, req_qty - avail_c)
                    day_gap[c_id] += gap_c
                    if n_c > 1e-6:
                        component_caps.append(avail_c / n_c)

                x = min(u, min(component_caps)) if component_caps else u

                # Consume materials in exact BOM proportion
                for comp in bom.components:
                    c_id = comp.component_item_id
                    n_c = comp.per_unit_need
                    needed = x * n_c
                    day_fulfilled[c_id] += needed
                    # Take from reservation first, then free
                    r_avail = resv.get((o.order_id, c_id), 0.0)
                    take_r = min(r_avail, needed)
                    resv[(o.order_id, c_id)] = r_avail - take_r
                    take_free = needed - take_r
                    free[c_id] -= take_free

            order_x[o.order_id] += x
            cap_left[o.production_line_id] -= x
            day_output[o.output_item_id] += x

            # Record limiting factors (§9.5)
            if u < target_catchup - 1e-6:
                # Capacity-limited
                order_limiting_factors[o.order_id].append(
                    OrderLimitingFactor(
                        type="capacity",
                        line_name=line_snap.name if line_snap else o.production_line_id,
                        blocked_days=1,
                        units_lost=target_catchup - u,
                    )
                )
            if x < u - 1e-6 and bom and bom.components:
                # Material-limited by min over c (avail_c / n_c)
                min_ratio = min(
                    (
                        free.get(c.component_item_id, 0.0)
                        + resv.get((o.order_id, c.component_item_id), 0.0)
                    )
                    / c.per_unit_need
                    for c in bom.components
                    if c.per_unit_need > 1e-6
                )
                for comp in bom.components:
                    c_avail = free.get(comp.component_item_id, 0.0) + resv.get(
                        (o.order_id, comp.component_item_id), 0.0
                    )
                    ratio = c_avail / comp.per_unit_need
                    if abs(ratio - min_ratio) < 1e-6:
                        c_sku = (
                            snapshot.items[comp.component_item_id].sku
                            if comp.component_item_id in snapshot.items
                            else comp.component_item_id
                        )
                        order_limiting_factors[o.order_id].append(
                            OrderLimitingFactor(
                                type="material",
                                item_sku=c_sku,
                                blocked_days=1,
                                units_lost=u - x,
                            )
                        )

            # Check completion
            if (
                order_x[o.order_id] >= o.remaining_qty - 1e-6
                and order_completion_day[o.order_id] is None
            ):
                order_completion_day[o.order_id] = d
                events.append(
                    SimulationEvent(
                        day=d,
                        date=curr_date,
                        type="order_completed",
                        item_sku=snapshot.items[o.output_item_id].sku
                        if o.output_item_id in snapshot.items
                        else None,
                        quantity=order_x[o.order_id],
                        message=f"Order {o.number} completed on Day {d}",
                    )
                )

        # 3. Independent demand (org working days; sorted by item_id)
        is_org_work = (
            curr_date.weekday() in snapshot.org_working_days
            and curr_date not in snapshot.org_holidays
        )
        for item_id in sorted(snapshot.items.keys()):
            if is_org_work:
                d_need = independent_demand[item_id][d] + item_backlog[item_id]
                give = min(free[item_id], d_need)
                free[item_id] -= give
                day_requested[item_id] += d_need
                day_fulfilled[item_id] += give
                gap_val = d_need - give
                day_gap[item_id] += gap_val
                item_backlog[item_id] = gap_val

        # 4. Production output becomes stock at end of day (available from d + 1)
        for p_id, out_qty in day_output.items():
            free[p_id] += out_qty

        # 5. Record daily state per item
        for item_id in snapshot.items:
            # Physical stock S_i = free[i] + sum over o of resv[o, i]
            resv_sum = sum(resv.get((o.order_id, item_id), 0.0) for o in sorted_orders)
            physical_closing = round(free[item_id] + resv_sum, 4)

            # Invariant: physical stock closing >= 0 (D-03)
            assert physical_closing >= -1e-6, f"Negative stock on {item_id}: {physical_closing}"
            physical_closing = max(0.0, physical_closing)

            pol = snapshot.stock_policies.get(item_id)
            ss_val = pol.safety_stock if pol else 0.0

            # Strict < rule for below safety (D-06)
            is_below_ss = physical_closing < (ss_val - 1e-6)

            # Check if shortage started today
            if day_gap[item_id] > 1e-6:
                events.append(
                    SimulationEvent(
                        day=d,
                        date=curr_date,
                        type="shortage_start",
                        item_sku=snapshot.items[item_id].sku,
                        quantity=round(day_gap[item_id], 4),
                        message=(
                            f"{snapshot.items[item_id].sku} short by "
                            f"{day_gap[item_id]:.4f} {snapshot.items[item_id].uom}"
                        ),
                    )
                )

            # Daily record (pab will be computed in Net Requirement pass)
            daily_records[item_id].append(
                DailyItemRecord(
                    date=curr_date,
                    day=d,
                    opening=round(opening_day_free[item_id] + resv_sum, 4),
                    receipts=round(day_receipts[item_id], 4),
                    requested=round(day_requested[item_id], 4),
                    fulfilled=round(day_fulfilled[item_id], 4),
                    gap=round(day_gap[item_id], 4),
                    closing=physical_closing,
                    safety_stock=ss_val,
                    pab=0.0,  # backfilled below
                    is_below_safety=is_below_ss,
                )
            )

        # 6. Replenishment policy decisions (§9.8)
        if scenario.options.replenishment_policy == ReplenishmentPolicy.REORDER_POINT:
            for item_id, pol in snapshot.stock_policies.items():
                if pol.reorder_level <= 0.0:
                    continue
                # Inventory position IP = closing + on_order - backlog
                closing_stock = daily_records[item_id][-1].closing
                on_order = sum(
                    line.open_qty
                    for lines in supply_by_date.values()
                    for line in lines
                    if line.item_id == item_id and line.expected_date > curr_date
                )
                ip = closing_stock + on_order - item_backlog[item_id]
                if ip <= pol.reorder_level:
                    # Find preferred supplier
                    cat_candidates = [c for c in snapshot.catalogue if c.item_id == item_id]
                    if not cat_candidates:
                        continue
                    cat_entry = next(
                        (c for c in cat_candidates if c.is_preferred), cat_candidates[0]
                    )

                    # Calculate order quantity
                    target_q = pol.reorder_qty or (
                        (pol.max_stock - ip) if pol.max_stock else pol.reorder_level
                    )
                    q = max(cat_entry.min_order_qty, target_q)
                    mult = cat_entry.order_multiple
                    if mult > 1e-6:
                        remainder = (q - cat_entry.min_order_qty) % mult
                        if remainder > 1e-6:
                            q += mult - remainder

                    # Budget check
                    p_factor = price_factors.get(
                        item_id, price_factors.get(cat_entry.supplier_id, 1.0)
                    )
                    cost = q * cat_entry.unit_price * p_factor

                    if budget_limit_val is not None and (budget_used + cost > budget_limit_val):
                        budget_blocked_count += 1
                        events.append(
                            SimulationEvent(
                                day=d,
                                date=curr_date,
                                type="budget_blocked",
                                item_sku=snapshot.items[item_id].sku,
                                message=(
                                    f"Replenishment of {q} {snapshot.items[item_id].sku} "
                                    "blocked by budget"
                                ),
                            )
                        )
                    else:
                        budget_used += cost
                        arr_d = d + 1 + cat_entry.lead_time_days
                        arr_dt = start_date + timedelta(days=arr_d - 1)
                        new_sim_line = SupplyLineSnapshot(
                            line_id=f"replenish-{item_id}-{d}",
                            po_id=f"replenish-po-{item_id}-{d}",
                            po_number=f"REP-{item_id[:4]}-{d}",
                            supplier_id=cat_entry.supplier_id,
                            item_id=item_id,
                            ordered_qty=q,
                            open_qty=q,
                            expected_date=arr_dt,
                            unit_price=cat_entry.unit_price,
                            is_virtual=True,
                        )
                        supply_by_date.setdefault(arr_dt, []).append(new_sim_line)
                        simulated_replenishment_orders.append(new_sim_line)

    # Post-process Net Requirements and backfill PAB in daily records
    item_results: list[ItemSimulationResult] = []
    items_with_shortage = 0
    earliest_shortage: dict[str, Any] | None = None
    total_safety_violation_days = 0

    for item_id, item_snap in snapshot.items.items():
        pol = snapshot.stock_policies.get(item_id)
        ss_val = pol.safety_stock if pol else 0.0
        reorder_val = pol.reorder_level if pol else 0.0

        pab_series, net_req = calculate_net_requirement(
            opening_stock=opening_stocks.get(item_id, 0.0),
            safety_stock=ss_val,
            dates=dates,
            daily_receipts=daily_receipts_by_item[item_id],
            daily_gross_requirements=daily_gross_by_item[item_id],
        )

        # Backfill PAB in daily records
        rec_list = daily_records[item_id]
        for idx, rec in enumerate(rec_list):
            rec_list[idx] = DailyItemRecord(
                date=rec.date,
                day=rec.day,
                opening=rec.opening,
                receipts=rec.receipts,
                requested=rec.requested,
                fulfilled=rec.fulfilled,
                gap=rec.gap,
                closing=rec.closing,
                safety_stock=rec.safety_stock,
                pab=pab_series[idx],
                is_below_safety=rec.is_below_safety,
            )

        # Shortage metrics (§9.6)
        shortage_days = sum(1 for r in rec_list if r.gap > 1e-6)
        first_shortage_day = next((r for r in rec_list if r.gap > 1e-6), None)
        first_shortage_dt = first_shortage_day.date if first_shortage_day else None
        peak_gap = max((r.gap for r in rec_list), default=0.0)
        deferred_total = sum(max(0.0, r.requested - r.fulfilled) for r in rec_list)
        ss_violation_days = sum(1 for r in rec_list if r.is_below_safety)
        total_safety_violation_days += ss_violation_days

        if shortage_days > 0:
            items_with_shortage += 1
            if first_shortage_day is not None:
                if earliest_shortage is None or first_shortage_day.day < earliest_shortage["day"]:
                    earliest_shortage = {
                        "item_id": item_id,
                        "sku": item_snap.sku,
                        "date": first_shortage_day.date.isoformat(),
                        "day": first_shortage_day.day,
                    }

        item_results.append(
            ItemSimulationResult(
                item_id=item_id,
                sku=item_snap.sku,
                name=item_snap.name,
                uom=item_snap.uom,
                opening_stock=round(opening_stocks.get(item_id, 0.0), 4),
                safety_stock=ss_val,
                reorder_level=reorder_val,
                first_shortage_date=first_shortage_dt,
                shortage_days=shortage_days,
                peak_daily_gap=round(peak_gap, 4),
                deferred_consumption_total=round(deferred_total, 4),
                net_requirement=net_req,
                safety_stock_violation_days=ss_violation_days,
                closing_stock_end=rec_list[-1].closing if rec_list else 0.0,
            )
        )

    # Post-process production order impacts (§9.7)
    order_results: list[OrderSimulationResult] = []
    delayed_orders_count = 0
    max_delay_days = 0
    max_delay_is_lower_bound = False

    for o in sorted_orders:
        comp_day = order_completion_day[o.order_id]
        b_o = order_b_o[o.order_id]
        planned_end_dt = o.planned_end_date
        item_sku = (
            snapshot.items[o.output_item_id].sku
            if o.output_item_id in snapshot.items
            else o.output_item_id
        )

        # Aggregate limiting factors
        mat_factors: dict[str, int] = {}
        cap_factors: dict[str, int] = {}
        for lf in order_limiting_factors[o.order_id]:
            if lf.type == "material" and lf.item_sku:
                mat_factors[lf.item_sku] = mat_factors.get(lf.item_sku, 0) + lf.blocked_days
            elif lf.type == "capacity" and lf.line_name:
                cap_factors[lf.line_name] = cap_factors.get(lf.line_name, 0) + lf.blocked_days

        merged_factors: list[OrderLimitingFactor] = [
            OrderLimitingFactor(type="material", item_sku=sku, blocked_days=bdays)
            for sku, bdays in mat_factors.items()
        ] + [
            OrderLimitingFactor(type="capacity", line_name=lname, blocked_days=bdays)
            for lname, bdays in cap_factors.items()
        ]

        if comp_day is not None:
            comp_dt = dates[comp_day - 1]
            delay = max(0, (comp_dt - planned_end_dt).days)
            is_lower_bound = False
        else:
            comp_dt = None
            if b_o <= H:
                # Lower bound delay: (H + 1) - b_o
                delay = (H + 1) - b_o
                is_lower_bound = True
            else:
                delay = 0
                is_lower_bound = False

        if delay > 0:
            delayed_orders_count += 1
            if delay > max_delay_days:
                max_delay_days = delay
                max_delay_is_lower_bound = is_lower_bound

        order_results.append(
            OrderSimulationResult(
                order_id=o.order_id,
                number=o.number,
                item_sku=item_sku,
                quantity=o.quantity,
                planned_start=o.planned_start_date,
                planned_end=o.planned_end_date,
                simulated_completion_date=comp_dt,
                delay_days=delay,
                delay_is_lower_bound=is_lower_bound,
                units_completed_in_horizon=round(order_x[o.order_id], 4),
                limiting_factors=merged_factors,
                is_virtual=o.is_virtual,
            )
        )

    # Cost calculations (§9.9)
    simulated_replenishment_val = sum(
        line.open_qty * line.unit_price for line in simulated_replenishment_orders
    )

    summary_stats = {
        "items_simulated": len(snapshot.items),
        "items_with_shortage": items_with_shortage,
        "earliest_shortage": earliest_shortage,
        "total_net_requirement_items": sum(
            1 for item in item_results if item.net_requirement.quantity > 1e-6
        ),
        "safety_stock_violation_item_days": total_safety_violation_days,
        "production_orders": {
            "total": len(sorted_orders),
            "delayed": delayed_orders_count,
            "max_delay_days": max_delay_days,
            "max_delay_is_lower_bound": max_delay_is_lower_bound,
        },
        "costs": {
            "committed_receipts_value": round(committed_receipts_value, 2),
            "simulated_replenishment_value": round(simulated_replenishment_val, 2),
            "price_change_impact": 0.0,
            "expedite_premium": None,
            "currency": "INR",
        },
        "budget": {
            "limit": budget_limit_val,
            "used": round(budget_used, 2) if budget_limit_val is not None else 0.0,
            "blocked_orders": budget_blocked_count,
        },
        "provenance": "SIMULATED",
    }

    return (
        daily_records,
        item_results,
        order_results,
        events,
        summary_stats,
    )
