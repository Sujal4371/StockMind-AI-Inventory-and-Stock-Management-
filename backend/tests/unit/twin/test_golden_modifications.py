"""Unit tests for Digital Twin: Golden Tests GT-02 through GT-13 (Phase 1 §9.15)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.engines.twin.engine import simulate
from app.engines.twin.types import (
    BOMComponentSnapshot,
    BOMSnapshot,
    DemandSource,
    ForecastSnapshot,
    ItemSnapshot,
    ModificationType,
    ProductionLineSnapshot,
    ProductionOrderSnapshot,
    ReplenishmentPolicy,
    ScenarioDefinition,
    ScenarioModification,
    ScenarioOptions,
    SnapshotData,
    StockPolicySnapshot,
    SupplierCatalogueSnapshot,
    SupplyLineSnapshot,
)


@pytest.fixture
def base_test_snapshot() -> SnapshotData:
    """Base snapshot fixture with 2 items, 1 line, working calendar."""
    start_dt = date(2026, 10, 16)
    items = {
        "YARN": ItemSnapshot(item_id="YARN", sku="YARN", name="Raw Yarn", uom="kg"),
        "CLOTH": ItemSnapshot(item_id="CLOTH", sku="CLOTH", name="Woven Cloth", uom="m"),
    }
    boms = {
        "CLOTH": BOMSnapshot(
            bom_id="BOM-1",
            output_item_id="CLOTH",
            output_quantity=1.0,
            components=[BOMComponentSnapshot(component_item_id="YARN", qty_per_output=2.0)],
        )
    }
    lines = {
        "LINE-1": ProductionLineSnapshot(
            line_id="LINE-1",
            name="Main Line",
            capacity_per_day=50.0,
            working_days=[0, 1, 2, 3, 4, 5, 6],
            holidays=[],
        )
    }
    return SnapshotData(
        as_of=datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        start_date=start_dt,
        content_hash="sha256:testbasehash",
        org_id="org-test",
        items=items,
        opening_stocks={"YARN": 200.0, "CLOTH": 0.0},
        stock_policies={
            "YARN": StockPolicySnapshot(item_id="YARN", safety_stock=20.0, reorder_level=50.0),
            "CLOTH": StockPolicySnapshot(item_id="CLOTH", safety_stock=0.0, reorder_level=0.0),
        },
        supply_lines=[
            SupplyLineSnapshot(
                line_id="SL-1",
                po_id="PO-100",
                po_number="PO-100",
                supplier_id="SUPP-1",
                item_id="YARN",
                ordered_qty=100.0,
                open_qty=100.0,
                expected_date=date(2026, 10, 20),
                unit_price=50.0,
            )
        ],
        boms=boms,
        production_orders=[],
        production_lines=lines,
        suppliers={"SUPP-1": "Supplier One", "SUPP-2": "Supplier Two"},
        catalogue=[
            SupplierCatalogueSnapshot(
                supplier_id="SUPP-1",
                item_id="YARN",
                unit_price=50.0,
                lead_time_days=4,
                min_order_qty=50.0,
                order_multiple=25.0,
            ),
            SupplierCatalogueSnapshot(
                supplier_id="SUPP-2",
                item_id="YARN",
                unit_price=55.0,
                lead_time_days=2,
                min_order_qty=500.0,
                order_multiple=100.0,
            ),
        ],
        org_working_days=[0, 1, 2, 3, 4, 5, 6],
        org_holidays=[],
    )


def test_gt_02_priority_competition(base_test_snapshot: SnapshotData) -> None:
    """GT-02: Two orders compete for one material, priorities 1 and 3."""
    # YARN available = 200 kg.
    # Order 1 (prio 1): needs 50 cloth = 100 kg yarn.
    # Order 2 (prio 3): needs 80 cloth = 160 kg yarn. Total yarn needed = 260 kg > 200 kg.
    start_dt = base_test_snapshot.start_date
    orders = [
        ProductionOrderSnapshot(
            order_id="ORD-1",
            number="ORD-1",
            output_item_id="CLOTH",
            quantity=50.0,
            remaining_qty=50.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=1,
            status="planned",
        ),
        ProductionOrderSnapshot(
            order_id="ORD-2",
            number="ORD-2",
            output_item_id="CLOTH",
            quantity=80.0,
            remaining_qty=80.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=3,
            status="planned",
        ),
    ]
    snap = SnapshotData(
        **{
            **base_test_snapshot.__dict__,
            "production_orders": orders,
            "supply_lines": [],  # isolate Day 1 competition with no incoming supply
        }
    )
    scenario = ScenarioDefinition(
        name="GT-02",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
    )
    result = simulate(snap, scenario)

    ord1 = next(o for o in result.production_orders if o.number == "ORD-1")
    ord2 = next(o for o in result.production_orders if o.number == "ORD-2")

    # Priority 1 order gets fully supplied and completes
    assert ord1.units_completed_in_horizon == pytest.approx(50.0, abs=1e-3)
    assert ord1.delay_days == 0

    # Priority 3 order only gets remaining material (100 kg / 2 = 50 cloth) and is delayed
    assert ord2.units_completed_in_horizon == pytest.approx(50.0, abs=1e-3)
    assert ord2.delay_days > 0


def test_gt_03_reservation_ring_fence(base_test_snapshot: SnapshotData) -> None:
    """GT-03: Reservation ring-fence. Reserved lower-priority order keeps reserved material."""
    start_dt = base_test_snapshot.start_date
    # YARN opening = 200 kg.
    # ORD-2 (prio 3) has 60 kg YARN reserved in warehouse.
    # ORD-1 (prio 1) needs 180 kg YARN, but only 140 kg is free!
    # ORD-1 should only be able to take 140 kg (70 cloth), NOT ORD-2's 60 kg reserved yarn!
    orders = [
        ProductionOrderSnapshot(
            order_id="ORD-1",
            number="ORD-1",
            output_item_id="CLOTH",
            quantity=90.0,
            remaining_qty=90.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=1,
            status="planned",
        ),
        ProductionOrderSnapshot(
            order_id="ORD-2",
            number="ORD-2",
            output_item_id="CLOTH",
            quantity=30.0,
            remaining_qty=30.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=3,
            status="released",
            reserved_materials={"YARN": 60.0},
        ),
    ]
    snap = SnapshotData(
        **{
            **base_test_snapshot.__dict__,
            "production_orders": orders,
            "supply_lines": [],  # isolate without future incoming PO arrivals
        }
    )
    scenario = ScenarioDefinition(
        name="GT-03",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
    )
    result = simulate(snap, scenario)

    ord1 = next(o for o in result.production_orders if o.number == "ORD-1")
    ord2 = next(o for o in result.production_orders if o.number == "ORD-2")

    # ORD-1 could only use unreserved free stock (140 kg -> 70 cloth)
    assert ord1.units_completed_in_horizon == pytest.approx(70.0, abs=1e-3)
    # ORD-2 used its 60 kg reserved yarn to produce 30 cloth and completed!
    assert ord2.units_completed_in_horizon == pytest.approx(30.0, abs=1e-3)


def test_gt_04_capacity_change(base_test_snapshot: SnapshotData) -> None:
    """GT-04: capacity_change -50%. Output per day halves; no material gap."""
    start_dt = base_test_snapshot.start_date
    # 500 kg YARN on hand (plenty of material)
    orders = [
        ProductionOrderSnapshot(
            order_id="ORD-CAP",
            number="ORD-CAP",
            output_item_id="CLOTH",
            quantity=50.0,
            remaining_qty=50.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,  # Planned 1 day (cap is 50/day normally)
            priority=1,
            status="planned",
        )
    ]
    snap = SnapshotData(
        **{
            **base_test_snapshot.__dict__,
            "opening_stocks": {"YARN": 500.0, "CLOTH": 0.0},
            "production_orders": orders,
        }
    )
    scenario = ScenarioDefinition(
        name="GT-04",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
        modifications=[
            ScenarioModification(
                type=ModificationType.CAPACITY_CHANGE,
                production_line_id="LINE-1",
                pct=-50.0,  # Capacity drops from 50 to 25/day
                from_day=1,
                to_day=7,
            )
        ],
    )
    result = simulate(snap, scenario)
    ord_cap = next(o for o in result.production_orders if o.number == "ORD-CAP")

    # In 1 day it only produces 25 units instead of 50
    # Day 2 it produces remaining 25 units and completes on Day 2
    assert ord_cap.simulated_completion_date == start_dt + timedelta(days=1)  # Day 2
    assert ord_cap.delay_days == 1
    # Limiting factor is capacity, not material
    assert any(lf.type == "capacity" for lf in ord_cap.limiting_factors)


def test_gt_05_urgent_production_order(base_test_snapshot: SnapshotData) -> None:
    """GT-05: urgent_production_order adds virtual order with priority 1
    consuming material first."""
    start_dt = base_test_snapshot.start_date
    orders = [
        ProductionOrderSnapshot(
            order_id="ORD-EXISTING",
            number="ORD-EXISTING",
            output_item_id="CLOTH",
            quantity=80.0,  # needs 160 kg YARN
            remaining_qty=80.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt + timedelta(days=1),
            priority=2,
            status="planned",
        )
    ]
    snap = SnapshotData(**{**base_test_snapshot.__dict__, "production_orders": orders})
    # Virtual urgent order needs 50 cloth = 100 kg YARN on Day 1 with priority 1
    scenario = ScenarioDefinition(
        name="GT-05",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
        modifications=[
            ScenarioModification(
                type=ModificationType.URGENT_PRODUCTION_ORDER,
                item_id="CLOTH",
                quantity=50.0,
                start_day=1,
                end_day=1,
                priority=1,
                production_line_id="LINE-1",
            )
        ],
    )
    result = simulate(snap, scenario)

    v_order = next(o for o in result.production_orders if o.is_virtual)
    assert v_order.units_completed_in_horizon == pytest.approx(50.0, abs=1e-3)


def test_gt_06_supplier_unavailable_defer_vs_cancel(base_test_snapshot: SnapshotData) -> None:
    """GT-06: supplier_unavailable defer moves to to_day + 1 vs cancel removes line."""
    # Defer mode
    scenario_defer = ScenarioDefinition(
        name="GT-06 Defer",
        horizon_days=10,
        modifications=[
            ScenarioModification(
                type=ModificationType.SUPPLIER_UNAVAILABLE,
                supplier_id="SUPP-1",
                from_day=3,
                to_day=6,
                open_po_handling="defer",
            )
        ],
    )
    res_defer = simulate(base_test_snapshot, scenario_defer)
    # Original expected date was Day 5 (2026-10-20), window is Days 3-6
    # Deferred arrival is Day 7 (to_day + 1)
    day7_rec = res_defer.daily_records["YARN"][6]
    assert day7_rec.receipts == pytest.approx(100.0, abs=1e-3)

    # Cancel mode
    scenario_cancel = ScenarioDefinition(
        name="GT-06 Cancel",
        horizon_days=10,
        modifications=[
            ScenarioModification(
                type=ModificationType.SUPPLIER_UNAVAILABLE,
                supplier_id="SUPP-1",
                from_day=3,
                to_day=6,
                open_po_handling="cancel",
            )
        ],
    )
    res_cancel = simulate(base_test_snapshot, scenario_cancel)
    total_receipts = sum(r.receipts for r in res_cancel.daily_records["YARN"])
    assert total_receipts == pytest.approx(0.0, abs=1e-3)


def test_gt_07_cancel_wins_over_delay(base_test_snapshot: SnapshotData) -> None:
    """GT-07: cancel_po + supplier_delay on the same PO -> cancel wins, warning emitted."""
    scenario = ScenarioDefinition(
        name="GT-07",
        horizon_days=7,
        modifications=[
            ScenarioModification(type=ModificationType.CANCEL_PO, po_id="PO-100"),
            ScenarioModification(
                type=ModificationType.SUPPLIER_DELAY,
                supplier_id="SUPP-1",
                delay_days=3,
                po_ids=["PO-100"],
            ),
        ],
    )
    result = simulate(base_test_snapshot, scenario)
    total_receipts = sum(r.receipts for r in result.daily_records["YARN"])
    assert total_receipts == pytest.approx(0.0, abs=1e-3)
    assert any("ignored" in w.lower() for w in result.warnings)


def test_gt_08_switch_supplier_moq(base_test_snapshot: SnapshotData) -> None:
    """GT-08: switch_supplier with target MOQ 500 and open qty 100 rounds up to 500."""
    scenario = ScenarioDefinition(
        name="GT-08",
        horizon_days=10,
        modifications=[
            ScenarioModification(
                type=ModificationType.SWITCH_SUPPLIER,
                item_id="YARN",
                from_supplier_id="SUPP-1",
                to_supplier_id="SUPP-2",  # MOQ = 500
                scope="open_po_lines",
                order_day=1,
            )
        ],
    )
    result = simulate(base_test_snapshot, scenario)
    # Supplier 2 has lead time 2 days -> arrives Day 3 (2026-10-18)
    # Quantity is rounded up to MOQ 500 kg
    day3_rec = result.daily_records["YARN"][2]
    assert day3_rec.receipts == pytest.approx(500.0, abs=1e-3)


def test_gt_09_firm_fence_forecast_netting(base_test_snapshot: SnapshotData) -> None:
    """GT-09: Firm fence + forecast netting. Extra demand = max(0, F - firm) beyond fence only."""
    # Firm fence = 5 days.
    # In week 2 (days 6-7), forecast = 100 kg YARN.
    # No firm orders in week 2 -> firm = 0 -> extra = 100 kg.
    fc = {
        "YARN": ForecastSnapshot(
            item_id="YARN",
            weekly_points={"2026-W43": 100.0},  # Days beyond fence
        )
    }
    snap = SnapshotData(**{**base_test_snapshot.__dict__, "forecasts": fc})
    scenario = ScenarioDefinition(
        name="GT-09",
        horizon_days=10,
        options=ScenarioOptions(
            demand_source=DemandSource.ORDERS_PLUS_FORECAST,
            firm_fence_days=5,
        ),
    )
    result = simulate(snap, scenario)

    # Days 1-5 have zero independent requested demand
    for d in range(5):
        assert result.daily_records["YARN"][d].requested == pytest.approx(0.0, abs=1e-3)

    # Days after fence have positive demand spread evenly
    post_fence_demand = sum(result.daily_records["YARN"][d].requested for d in range(5, 10))
    assert post_fence_demand > 0.0


def test_gt_10_demand_change_firm(base_test_snapshot: SnapshotData) -> None:
    """GT-10: demand_change +30%, scope firm multiplies order quantity by 1.3."""
    start_dt = base_test_snapshot.start_date
    orders = [
        ProductionOrderSnapshot(
            order_id="ORD-1",
            number="ORD-1",
            output_item_id="CLOTH",
            quantity=100.0,
            remaining_qty=100.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=1,
            status="planned",
        )
    ]
    snap = SnapshotData(
        **{
            **base_test_snapshot.__dict__,
            "opening_stocks": {"YARN": 1000.0, "CLOTH": 0.0},
            "production_orders": orders,
        }
    )
    scenario = ScenarioDefinition(
        name="GT-10",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
        modifications=[
            ScenarioModification(
                type=ModificationType.DEMAND_CHANGE,
                pct=30.0,
                scope="firm",
                from_day=1,
                to_day=7,
            )
        ],
    )
    result = simulate(snap, scenario)
    o = next(ord for ord in result.production_orders if ord.number == "ORD-1")
    assert o.quantity == pytest.approx(130.0, abs=1e-3)


def test_gt_11_reorder_point_with_budget(base_test_snapshot: SnapshotData) -> None:
    """GT-11: Reorder-point policy respects budget_limit and emits budget_blocked event."""
    # YARN reorder level is 50. Opening stock is 30 <= 50.
    snap = SnapshotData(
        **{
            **base_test_snapshot.__dict__,
            "opening_stocks": {"YARN": 30.0, "CLOTH": 0.0},
            "supply_lines": [],  # no incoming POs
        }
    )
    # Budget = 100 INR. Catalogue price is 50 INR/kg, MOQ = 50 kg -> cost = 2500 INR > 100 INR!
    scenario = ScenarioDefinition(
        name="GT-11",
        horizon_days=7,
        options=ScenarioOptions(
            replenishment_policy=ReplenishmentPolicy.REORDER_POINT,
        ),
        modifications=[
            ScenarioModification(
                type=ModificationType.BUDGET_LIMIT,
                amount=100.0,
            )
        ],
    )
    result = simulate(snap, scenario)
    assert any(e.type == "budget_blocked" for e in result.events)


def test_gt_12_overdue_po_rule(base_test_snapshot: SnapshotData) -> None:
    """GT-12: Overdue PO rule defaults to arriving on Day 1."""
    start_dt = base_test_snapshot.start_date
    overdue_line = SupplyLineSnapshot(
        line_id="SL-OVERDUE",
        po_id="PO-OLD",
        po_number="PO-OLD",
        supplier_id="SUPP-1",
        item_id="YARN",
        ordered_qty=80.0,
        open_qty=80.0,
        expected_date=start_dt - timedelta(days=5),  # 5 days in past
        unit_price=50.0,
    )
    snap = SnapshotData(**{**base_test_snapshot.__dict__, "supply_lines": [overdue_line]})
    scenario = ScenarioDefinition(name="GT-12", horizon_days=7)
    result = simulate(snap, scenario)
    day1_rec = result.daily_records["YARN"][0]
    assert day1_rec.receipts == pytest.approx(80.0, abs=1e-3)


def test_gt_13_past_order_window(base_test_snapshot: SnapshotData) -> None:
    """GT-13: Order window entirely in the past means P_o = Q_o from Day 1 and flagged late."""
    start_dt = base_test_snapshot.start_date
    past_order = ProductionOrderSnapshot(
        order_id="ORD-PAST",
        number="ORD-PAST",
        output_item_id="CLOTH",
        quantity=50.0,
        remaining_qty=50.0,
        production_line_id="LINE-1",
        planned_start_date=start_dt - timedelta(days=10),
        planned_end_date=start_dt - timedelta(days=5),
        priority=1,
        status="planned",
    )
    snap = SnapshotData(
        **{
            **base_test_snapshot.__dict__,
            "opening_stocks": {"YARN": 200.0, "CLOTH": 0.0},
            "production_orders": [past_order],
        }
    )
    scenario = ScenarioDefinition(
        name="GT-13",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
    )
    result = simulate(snap, scenario)
    o = next(ord for ord in result.production_orders if ord.number == "ORD-PAST")
    assert o.delay_days > 0
