"""Unit tests for Digital Twin: Golden Test 1 (Phase 1 §9.15).

Verifies the exact 7-day worked example:
- Baseline run with COT-40S and DYE-RED BOM
- Exact metric assertions: coupled consumption, net requirement vs naive sum,
  strict safety stock rule.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.engines.twin.engine import simulate
from app.engines.twin.types import (
    BOMComponentSnapshot,
    BOMSnapshot,
    DemandSource,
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
def golden_test_1_snapshot() -> SnapshotData:
    """Fixture reproducing §9.15 setup exactly."""
    start_dt = date(2026, 10, 16)  # Day 1

    items = {
        "COT-40S": ItemSnapshot(item_id="COT-40S", sku="COT-40S", name="Cotton Yarn 40s", uom="kg"),
        "DYE-RED": ItemSnapshot(item_id="DYE-RED", sku="DYE-RED", name="Reactive Red", uom="kg"),
        "FAB-ROLL": ItemSnapshot(
            item_id="FAB-ROLL", sku="FAB-ROLL", name="Dyed cotton fabric roll", uom="roll"
        ),
    }

    opening = {
        "COT-40S": 400.0,
        "DYE-RED": 40.0,
        "FAB-ROLL": 0.0,
    }

    policies = {
        "COT-40S": StockPolicySnapshot(item_id="COT-40S", safety_stock=100.0, reorder_level=250.0),
        "DYE-RED": StockPolicySnapshot(item_id="DYE-RED", safety_stock=5.0, reorder_level=10.0),
        "FAB-ROLL": StockPolicySnapshot(item_id="FAB-ROLL", safety_stock=0.0, reorder_level=0.0),
    }

    boms = {
        "FAB-ROLL": BOMSnapshot(
            bom_id="BOM-FAB-1",
            output_item_id="FAB-ROLL",
            output_quantity=1.0,
            components=[
                BOMComponentSnapshot(
                    component_item_id="COT-40S", qty_per_output=15.0, scrap_pct=0.0
                ),
                BOMComponentSnapshot(
                    component_item_id="DYE-RED", qty_per_output=0.5, scrap_pct=0.0
                ),
            ],
        )
    }

    # All days are working days for the golden test fixture
    lines = {
        "L1": ProductionLineSnapshot(
            line_id="L1",
            name="Line L1",
            capacity_per_day=10.0,
            working_days=[0, 1, 2, 3, 4, 5, 6],  # Mon-Sun
            holidays=[],
        )
    }

    # MO-1: 60 rolls, planned Day 1 to Day 6 (10/day), priority 1
    orders = [
        ProductionOrderSnapshot(
            order_id="MO-1",
            number="MO-1",
            output_item_id="FAB-ROLL",
            quantity=60.0,
            remaining_qty=60.0,
            production_line_id="L1",
            planned_start_date=start_dt,  # Day 1
            planned_end_date=date(2026, 10, 21),  # Day 6
            priority=1,
            status="planned",
        )
    ]

    # PO-1: 300 kg COT-40S from Supplier A, expected Day 3 (2026-10-18)
    supply = [
        SupplyLineSnapshot(
            line_id="POL-1",
            po_id="PO-1",
            po_number="PO-1",
            supplier_id="SUPP-A",
            item_id="COT-40S",
            ordered_qty=300.0,
            open_qty=300.0,
            expected_date=date(2026, 10, 18),  # Day 3
            unit_price=250.0,
        )
    ]

    catalogue = [
        SupplierCatalogueSnapshot(
            supplier_id="SUPP-A",
            item_id="COT-40S",
            unit_price=250.0,
            lead_time_days=3,
            min_order_qty=100.0,
            order_multiple=50.0,
        )
    ]

    return SnapshotData(
        as_of=datetime(2026, 10, 15, 18, 0, tzinfo=UTC),
        start_date=start_dt,
        content_hash="sha256:gt01testsnapshot",
        org_id="org-test",
        items=items,
        opening_stocks=opening,
        stock_policies=policies,
        supply_lines=supply,
        boms=boms,
        production_orders=orders,
        production_lines=lines,
        suppliers={"SUPP-A": "Supplier A"},
        catalogue=catalogue,
        org_working_days=[0, 1, 2, 3, 4, 5, 6],
        org_holidays=[],
    )


def test_gt_01_baseline(golden_test_1_snapshot: SnapshotData) -> None:
    """GT-01: Verify baseline simulation matches hand calculation (§9.15)."""
    scenario = ScenarioDefinition(
        name="GT-01 Baseline",
        horizon_days=7,
        options=ScenarioOptions(
            demand_source=DemandSource.ORDERS_ONLY,
            replenishment_policy=ReplenishmentPolicy.NONE,
        ),
        modifications=[],
    )

    result = simulate(golden_test_1_snapshot, scenario)

    cot = next(it for it in result.items if it.sku == "COT-40S")
    dye = next(it for it in result.items if it.sku == "DYE-RED")
    mo1 = next(o for o in result.production_orders if o.number == "MO-1")

    # Assertions from Table §9.15
    # COT-40S
    assert cot.first_shortage_date == date(2026, 10, 20)  # Day 5
    assert cot.shortage_days == 3
    assert cot.peak_daily_gap == pytest.approx(150.0, abs=1e-3)
    # Net requirement is 200, NOT 350!
    assert cot.net_requirement.quantity == pytest.approx(200.0, abs=1e-3)
    assert cot.net_requirement.first_needed_date == date(2026, 10, 20)  # Day 5
    # Safety stock violations: Days 5, 6, 7 (Days 2 & 4 are exactly 100 == SS, so not violations)
    assert cot.safety_stock_violation_days == 3
    assert cot.closing_stock_end == pytest.approx(0.0, abs=1e-3)

    # DYE-RED: Coupled consumption (D-04)
    assert dye.shortage_days == 0
    # Closing stock on Day 7 = 16.6667 (only 23.3333 kg consumed for the 46.6667 rolls produced)
    assert dye.closing_stock_end == pytest.approx(16.6667, abs=1e-3)

    # MO-1: Production impact
    assert mo1.units_completed_in_horizon == pytest.approx(46.6667, abs=1e-3)
    assert mo1.delay_days >= 2
    assert mo1.delay_is_lower_bound is True

    # Check daily closing stocks on COT-40S
    cot_records = result.daily_records["COT-40S"]
    assert [r.closing for r in cot_records] == pytest.approx(
        [250.0, 100.0, 250.0, 100.0, 0.0, 0.0, 0.0], abs=1e-3
    )
    assert [r.is_below_safety for r in cot_records] == [
        False,
        False,
        False,
        False,
        True,
        True,
        True,
    ]


def test_gt_01_delay_scenario(golden_test_1_snapshot: SnapshotData) -> None:
    """GT-01: Verify supplier delay scenario (+3 days) matches §9.15."""
    scenario = ScenarioDefinition(
        name="GT-01 Delay +3d",
        horizon_days=7,
        options=ScenarioOptions(
            demand_source=DemandSource.ORDERS_ONLY,
            replenishment_policy=ReplenishmentPolicy.NONE,
        ),
        modifications=[
            ScenarioModification(
                type=ModificationType.SUPPLIER_DELAY,
                supplier_id="SUPP-A",
                delay_days=3,
            )
        ],
    )

    result = simulate(golden_test_1_snapshot, scenario)

    cot = next(it for it in result.items if it.sku == "COT-40S")
    dye = next(it for it in result.items if it.sku == "DYE-RED")
    mo1 = next(o for o in result.production_orders if o.number == "MO-1")

    # Assertions from Delay +3 d column in Table §9.15
    # First shortage shifts from Day 5 to Day 3 (2026-10-18)
    assert cot.first_shortage_date == date(2026, 10, 18)  # Day 3
    assert cot.shortage_days == 3
    assert cot.peak_daily_gap == pytest.approx(150.0, abs=1e-3)
    # Scenario net requirement is 350.0
    assert cot.net_requirement.quantity == pytest.approx(350.0, abs=1e-3)
    assert cot.net_requirement.first_needed_date == date(2026, 10, 18)  # Day 3
    # Safety stock violations: 4 (Days 3, 4, 5, 7)
    assert cot.safety_stock_violation_days == 4

    # DYE-RED: Closing stock Day 7 = 16.6667
    assert dye.closing_stock_end == pytest.approx(16.6667, abs=1e-3)

    # MO-1: Production impact
    assert mo1.units_completed_in_horizon == pytest.approx(46.6667, abs=1e-3)
    assert mo1.delay_days >= 2
    assert mo1.delay_is_lower_bound is True

    # Check daily closing stocks on COT-40S
    cot_records = result.daily_records["COT-40S"]
    assert [r.closing for r in cot_records] == pytest.approx(
        [250.0, 100.0, 0.0, 0.0, 0.0, 150.0, 0.0], abs=1e-3
    )
    assert [r.is_below_safety for r in cot_records] == [
        False,
        False,
        True,
        True,
        True,
        False,
        True,
    ]
