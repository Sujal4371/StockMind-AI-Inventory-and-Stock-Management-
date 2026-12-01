"""Scenario modification composition engine (Phase 1 §9.3)."""

from __future__ import annotations

import copy
from datetime import timedelta

from app.engines.twin.types import (
    BOMSnapshot,
    ModificationType,
    ProductionOrderSnapshot,
    ScenarioDefinition,
    SnapshotData,
    SupplyLineSnapshot,
)


class InvalidScenarioError(ValueError):
    """Raised when a scenario definition fails validation."""

    def __init__(self, message: str, json_path: str):
        super().__init__(f"{message} (at {json_path})")
        self.message = message
        self.json_path = json_path


def validate_scenario(snapshot: SnapshotData, scenario: ScenarioDefinition) -> None:
    """Validate scenario definition against snapshot entities (§9.3)."""
    if scenario.horizon_days < 7 or scenario.horizon_days > 90:
        raise InvalidScenarioError(
            f"Horizon days {scenario.horizon_days} must be between 7 and 90",
            "scenario.horizon_days",
        )

    supplier_delays_seen: set[str] = set()
    supplier_unavail_windows: dict[str, list[tuple[int, int]]] = {}
    capacity_changes_seen: dict[tuple[str | None, int], float] = {}

    for idx, mod in enumerate(scenario.modifications):
        prefix = f"scenario.modifications[{idx}]"

        # Check references
        if mod.supplier_id and mod.supplier_id not in snapshot.suppliers:
            raise InvalidScenarioError(
                f"Referenced supplier {mod.supplier_id} not found in snapshot",
                f"{prefix}.supplier_id",
            )
        if mod.from_supplier_id and mod.from_supplier_id not in snapshot.suppliers:
            raise InvalidScenarioError(
                f"Referenced from_supplier_id {mod.from_supplier_id} not found in snapshot",
                f"{prefix}.from_supplier_id",
            )
        if mod.to_supplier_id and mod.to_supplier_id not in snapshot.suppliers:
            raise InvalidScenarioError(
                f"Referenced to_supplier_id {mod.to_supplier_id} not found in snapshot",
                f"{prefix}.to_supplier_id",
            )
        if mod.item_id and mod.item_id not in snapshot.items:
            raise InvalidScenarioError(
                f"Referenced item {mod.item_id} not found in snapshot",
                f"{prefix}.item_id",
            )
        if mod.production_line_id and mod.production_line_id not in snapshot.production_lines:
            raise InvalidScenarioError(
                f"Referenced line {mod.production_line_id} not found in snapshot",
                f"{prefix}.production_line_id",
            )
        if mod.new_line_id and mod.new_line_id not in snapshot.production_lines:
            raise InvalidScenarioError(
                f"Referenced new_line_id {mod.new_line_id} not found in snapshot",
                f"{prefix}.new_line_id",
            )
        if mod.order_id and not any(o.order_id == mod.order_id for o in snapshot.production_orders):
            raise InvalidScenarioError(
                f"Referenced order {mod.order_id} not found in snapshot",
                f"{prefix}.order_id",
            )
        if mod.po_id and not any(line.po_id == mod.po_id for line in snapshot.supply_lines):
            raise InvalidScenarioError(
                f"Referenced PO {mod.po_id} not found in snapshot",
                f"{prefix}.po_id",
            )

        # Ambiguity / conflict checks
        if mod.type == ModificationType.SUPPLIER_DELAY:
            po_key = ",".join(sorted(mod.po_ids)) if mod.po_ids else "ALL"
            key = f"{mod.supplier_id}:{po_key}"
            if key in supplier_delays_seen:
                raise InvalidScenarioError(
                    f"Duplicate/ambiguous supplier_delay for supplier {mod.supplier_id}",
                    f"{prefix}.supplier_id",
                )
            supplier_delays_seen.add(key)

        elif mod.type == ModificationType.SUPPLIER_UNAVAILABLE:
            from_d = mod.from_day or 1
            to_d = mod.to_day or scenario.horizon_days
            if from_d > to_d:
                raise InvalidScenarioError("from_day must be <= to_day", f"{prefix}.from_day")
            supp_windows = supplier_unavail_windows.setdefault(mod.supplier_id or "", [])
            for w_from, w_to in supp_windows:
                if max(from_d, w_from) <= min(to_d, w_to):
                    raise InvalidScenarioError(
                        f"Overlapping supplier_unavailable window for {mod.supplier_id}",
                        f"{prefix}.from_day",
                    )
            supp_windows.append((from_d, to_d))

        elif mod.type == ModificationType.CAPACITY_CHANGE:
            from_d = mod.from_day or 1
            to_d = mod.to_day or scenario.horizon_days
            if from_d > to_d:
                raise InvalidScenarioError("from_day must be <= to_day", f"{prefix}.from_day")
            for day in range(from_d, to_d + 1):
                cap_key = (mod.production_line_id, day)
                if cap_key in capacity_changes_seen:
                    raise InvalidScenarioError(
                        f"Overlapping capacity_change on line {mod.production_line_id} day {day}",
                        f"{prefix}.from_day",
                    )
                capacity_changes_seen[cap_key] = mod.pct or 0.0


def apply_modifications(
    snapshot: SnapshotData,
    scenario: ScenarioDefinition,
) -> tuple[
    dict[str, float],  # opening_stocks
    list[SupplyLineSnapshot],  # effective supply lines
    list[ProductionOrderSnapshot],  # effective production orders
    dict[str, BOMSnapshot],  # effective boms
    dict[str, list[float]],  # line_capacity_factors (line_id -> list of float per day)
    dict[str, float],  # price_factors (supplier_id / item_id -> multiplier)
    dict[str, dict[str, float]],  # effective forecast points
    list[str],  # warnings
]:
    """Apply the 12 modification types in strict composition order (§9.3)."""
    validate_scenario(snapshot, scenario)

    H = scenario.horizon_days
    start_date = snapshot.start_date
    warnings: list[str] = []

    # 1. Item scope
    # (Items filtered if item_scope defined)
    opening_stocks = dict(snapshot.opening_stocks)
    boms = dict(snapshot.boms)
    forecasts: dict[str, dict[str, float]] = {
        item_id: dict(fc.weekly_points) for item_id, fc in snapshot.forecasts.items()
    }

    # 2. Supply set & overdue rule
    raw_lines: list[SupplyLineSnapshot] = []
    overdue_rule = scenario.options.overdue_po_rule or {"mode": "arrive_on_day", "day": 1}

    for line in snapshot.supply_lines:
        if line.is_unapproved and not scenario.options.include_unapproved_pos:
            continue

        if line.expected_date < start_date:
            mode = overdue_rule.get("mode", "arrive_on_day")
            if mode == "exclude":
                continue
            # Arrive on specified day
            arrive_day = int(overdue_rule.get("day", 1))
            new_date = start_date + timedelta(days=arrive_day - 1)
            line = SupplyLineSnapshot(
                line_id=line.line_id,
                po_id=line.po_id,
                po_number=line.po_number,
                supplier_id=line.supplier_id,
                item_id=line.item_id,
                ordered_qty=line.ordered_qty,
                open_qty=line.open_qty,
                expected_date=new_date,
                unit_price=line.unit_price,
                is_virtual=line.is_virtual,
                is_unapproved=line.is_unapproved,
            )

        raw_lines.append(line)

    # 3. cancel_po wins over other modifications on same PO
    cancelled_po_ids: set[str] = set()
    for mod in scenario.modifications:
        if mod.type == ModificationType.CANCEL_PO and mod.po_id:
            cancelled_po_ids.add(mod.po_id)

    supply_lines = [line for line in raw_lines if line.po_id not in cancelled_po_ids]

    # 4. switch_supplier & add_virtual_po
    virtual_po_counter = 1
    for mod in scenario.modifications:
        if mod.type == ModificationType.CANCEL_PO:
            continue

        if mod.type == ModificationType.ADD_VIRTUAL_PO:
            # P1 add_virtual_po
            cat_entry = next(
                (
                    c
                    for c in snapshot.catalogue
                    if c.supplier_id == mod.supplier_id and c.item_id == mod.item_id
                ),
                None,
            )
            lead_time = cat_entry.lead_time_days if cat_entry else 7
            unit_price = cat_entry.unit_price if cat_entry else 100.0
            order_day = mod.order_day or 1
            arr_date = start_date + timedelta(days=(order_day - 1) + lead_time)
            v_line = SupplyLineSnapshot(
                line_id=f"virt-line-{virtual_po_counter}",
                po_id=f"virt-po-{virtual_po_counter}",
                po_number=f"VPO-{virtual_po_counter:04d}",
                supplier_id=mod.supplier_id or "",
                item_id=mod.item_id or "",
                ordered_qty=float(mod.quantity or 0.0),
                open_qty=float(mod.quantity or 0.0),
                expected_date=arr_date,
                unit_price=unit_price,
                is_virtual=True,
            )
            virtual_po_counter += 1
            supply_lines.append(v_line)

        elif mod.type == ModificationType.SWITCH_SUPPLIER:
            # 8 switch_supplier
            target_cat = next(
                (
                    c
                    for c in snapshot.catalogue
                    if c.supplier_id == mod.to_supplier_id and c.item_id == mod.item_id
                ),
                None,
            )
            if not target_cat:
                raise InvalidScenarioError(
                    f"Catalogue entry missing for to_supplier_id {mod.to_supplier_id}",
                    "switch_supplier.to_supplier_id",
                )

            scope = mod.scope or "both"
            if scope in ("open_po_lines", "both"):
                new_supply: list[SupplyLineSnapshot] = []
                for line in supply_lines:
                    if line.supplier_id == mod.from_supplier_id and line.item_id == mod.item_id:
                        # Re-place with new supplier
                        needed_qty = line.open_qty
                        # Round up to new MOQ and multiple
                        moq = target_cat.min_order_qty or 1.0
                        mult = target_cat.order_multiple or 1.0
                        qty = max(needed_qty, moq)
                        if mult > 1e-6:
                            remainder = (qty - moq) % mult
                            if remainder > 1e-6:
                                qty += mult - remainder
                        order_day = mod.order_day or 1
                        arr_date = start_date + timedelta(
                            days=(order_day - 1) + target_cat.lead_time_days
                        )
                        new_line = SupplyLineSnapshot(
                            line_id=f"switched-{line.line_id}",
                            po_id=f"switched-{line.po_id}",
                            po_number=f"SW-{line.po_number}",
                            supplier_id=mod.to_supplier_id or "",
                            item_id=line.item_id,
                            ordered_qty=qty,
                            open_qty=qty,
                            expected_date=arr_date,
                            unit_price=target_cat.unit_price,
                            is_virtual=True,
                        )
                        new_supply.append(new_line)
                    else:
                        new_supply.append(line)
                supply_lines = new_supply

    # 5. supplier_unavailable
    for mod in scenario.modifications:
        if mod.type == ModificationType.SUPPLIER_UNAVAILABLE:
            from_d = mod.from_day or 1
            to_d = mod.to_day or H
            from_date = start_date + timedelta(days=from_d - 1)
            to_date = start_date + timedelta(days=to_d - 1)
            handling = mod.open_po_handling or "defer"

            new_supply = []
            for line in supply_lines:
                if line.supplier_id == mod.supplier_id:
                    if from_date <= line.expected_date <= to_date:
                        if handling == "cancel":
                            continue  # line removed
                        else:  # defer
                            deferred_date = start_date + timedelta(days=to_d)  # to_day + 1
                            line = SupplyLineSnapshot(
                                line_id=line.line_id,
                                po_id=line.po_id,
                                po_number=line.po_number,
                                supplier_id=line.supplier_id,
                                item_id=line.item_id,
                                ordered_qty=line.ordered_qty,
                                open_qty=line.open_qty,
                                expected_date=deferred_date,
                                unit_price=line.unit_price,
                                is_virtual=line.is_virtual,
                                is_unapproved=line.is_unapproved,
                            )
                new_supply.append(line)
            supply_lines = new_supply

    # 6. supplier_delay
    for mod in scenario.modifications:
        if mod.type == ModificationType.SUPPLIER_DELAY:
            delay = mod.delay_days or 0
            # Check for warnings on cancelled POs
            if mod.po_ids:
                for p_id in mod.po_ids:
                    if p_id in cancelled_po_ids:
                        warnings.append(f"supplier_delay on cancelled PO {p_id} ignored")
            else:
                for raw_l in raw_lines:
                    if raw_l.supplier_id == mod.supplier_id and raw_l.po_id in cancelled_po_ids:
                        warnings.append(f"supplier_delay on cancelled PO {raw_l.po_id} ignored")

            new_supply = []
            for line in supply_lines:
                if line.supplier_id == mod.supplier_id:
                    if mod.po_ids and line.po_id not in mod.po_ids:
                        new_supply.append(line)
                        continue
                    delayed_date = line.expected_date + timedelta(days=delay)
                    line = SupplyLineSnapshot(
                        line_id=line.line_id,
                        po_id=line.po_id,
                        po_number=line.po_number,
                        supplier_id=line.supplier_id,
                        item_id=line.item_id,
                        ordered_qty=line.ordered_qty,
                        open_qty=line.open_qty,
                        expected_date=delayed_date,
                        unit_price=line.unit_price,
                        is_virtual=line.is_virtual,
                        is_unapproved=line.is_unapproved,
                    )
                new_supply.append(line)
            supply_lines = new_supply

    # 7. reschedule_production_order
    production_orders = [copy.copy(o) for o in snapshot.production_orders]
    for mod in scenario.modifications:
        if mod.type == ModificationType.RESCHEDULE_PRODUCTION_ORDER and mod.order_id:
            for idx, order in enumerate(production_orders):
                if order.order_id == mod.order_id:
                    new_start = (
                        start_date + timedelta(days=(mod.new_start_day or 1) - 1)
                        if mod.new_start_day
                        else order.planned_start_date
                    )
                    new_end = (
                        start_date + timedelta(days=(mod.new_end_day or 1) - 1)
                        if mod.new_end_day
                        else order.planned_end_date
                    )
                    new_prio = mod.new_priority if mod.new_priority else order.priority
                    new_line = mod.new_line_id if mod.new_line_id else order.production_line_id
                    production_orders[idx] = ProductionOrderSnapshot(
                        order_id=order.order_id,
                        number=order.number,
                        output_item_id=order.output_item_id,
                        quantity=order.quantity,
                        remaining_qty=order.remaining_qty,
                        production_line_id=new_line,
                        planned_start_date=new_start,
                        planned_end_date=new_end,
                        priority=new_prio,
                        status=order.status,
                        reserved_materials=order.reserved_materials,
                        is_virtual=order.is_virtual,
                    )

    # 8. urgent_production_order
    virtual_order_counter = 1
    for mod in scenario.modifications:
        if mod.type == ModificationType.URGENT_PRODUCTION_ORDER:
            start_d = mod.start_day or 1
            end_d = mod.end_day or start_d
            start_dt = start_date + timedelta(days=start_d - 1)
            end_dt = start_date + timedelta(days=end_d - 1)
            v_order = ProductionOrderSnapshot(
                order_id=f"virt-mo-{virtual_order_counter}",
                number=f"VMO-{virtual_order_counter:04d}",
                output_item_id=mod.item_id or "",
                quantity=float(mod.quantity or 0.0),
                remaining_qty=float(mod.quantity or 0.0),
                production_line_id=mod.production_line_id
                or list(snapshot.production_lines.keys())[0],
                planned_start_date=start_dt,
                planned_end_date=end_dt,
                priority=mod.priority or 1,
                status="planned",
                is_virtual=True,
            )
            virtual_order_counter += 1
            production_orders.append(v_order)

    # 9. demand_change
    for mod in scenario.modifications:
        if mod.type == ModificationType.DEMAND_CHANGE:
            factor = 1.0 + (mod.pct or 0.0) / 100.0
            scope = mod.scope or "all"
            from_d = mod.from_day or 1
            to_d = mod.to_day or H
            from_dt = start_date + timedelta(days=from_d - 1)
            to_dt = start_date + timedelta(days=to_d - 1)

            # Firm orders
            if scope in ("all", "firm"):
                for idx, order in enumerate(production_orders):
                    item = snapshot.items.get(order.output_item_id)
                    matches_item = (not mod.item_ids) or (order.output_item_id in mod.item_ids)
                    matches_cat = (not mod.category_ids) or (
                        item and item.category_id in mod.category_ids
                    )
                    in_window = from_dt <= order.planned_start_date <= to_dt
                    if matches_item and matches_cat and in_window:
                        new_rem = order.remaining_qty * factor
                        new_qty = order.quantity * factor
                        production_orders[idx] = ProductionOrderSnapshot(
                            order_id=order.order_id,
                            number=order.number,
                            output_item_id=order.output_item_id,
                            quantity=new_qty,
                            remaining_qty=new_rem,
                            production_line_id=order.production_line_id,
                            planned_start_date=order.planned_start_date,
                            planned_end_date=order.planned_end_date,
                            priority=order.priority,
                            status=order.status,
                            reserved_materials=order.reserved_materials,
                            is_virtual=order.is_virtual,
                        )

            # Forecast
            if scope in ("all", "forecast"):
                for item_id, fc_pts in forecasts.items():
                    item = snapshot.items.get(item_id)
                    matches_item = (not mod.item_ids) or (item_id in mod.item_ids)
                    matches_cat = (not mod.category_ids) or (
                        item and item.category_id in mod.category_ids
                    )
                    if matches_item and matches_cat:
                        for wk, val in fc_pts.items():
                            fc_pts[wk] = val * factor

    # 10. capacity_change
    line_capacity_factors: dict[str, list[float]] = {
        lid: [1.0] * (H + 1) for lid in snapshot.production_lines
    }
    for mod in scenario.modifications:
        if mod.type == ModificationType.CAPACITY_CHANGE:
            factor = 1.0 + (mod.pct or 0.0) / 100.0
            from_d = mod.from_day or 1
            to_d = mod.to_day or H
            target_lines = (
                [mod.production_line_id]
                if mod.production_line_id
                else list(snapshot.production_lines.keys())
            )
            for lid in target_lines:
                for day in range(from_d, min(to_d, H) + 1):
                    line_capacity_factors[lid][day] = factor

    # 11. price_change
    price_factors: dict[str, float] = {}
    for mod in scenario.modifications:
        if mod.type == ModificationType.PRICE_CHANGE:
            factor = 1.0 + (mod.pct or 0.0) / 100.0
            if mod.all:
                for item_id in snapshot.items:
                    price_factors[item_id] = price_factors.get(item_id, 1.0) * factor
            if mod.item_ids:
                for item_id in mod.item_ids:
                    price_factors[item_id] = price_factors.get(item_id, 1.0) * factor
            if mod.supplier_id:
                price_factors[mod.supplier_id] = price_factors.get(mod.supplier_id, 1.0) * factor

    return (
        opening_stocks,
        supply_lines,
        production_orders,
        boms,
        line_capacity_factors,
        price_factors,
        forecasts,
        warnings,
    )
