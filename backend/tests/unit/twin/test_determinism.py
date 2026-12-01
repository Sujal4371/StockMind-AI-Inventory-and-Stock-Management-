"""Unit test for Digital Twin: GT-14 Determinism and reproducibility (Phase 1 §9.13)."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime

from app.engines.twin.engine import simulate
from app.engines.twin.types import (
    BOMComponentSnapshot,
    BOMSnapshot,
    DemandSource,
    ItemSnapshot,
    ModificationType,
    ProductionLineSnapshot,
    ProductionOrderSnapshot,
    ScenarioDefinition,
    ScenarioModification,
    ScenarioOptions,
    SnapshotData,
    StockPolicySnapshot,
    SupplierCatalogueSnapshot,
    SupplyLineSnapshot,
)


def _build_test_snapshot() -> SnapshotData:
    start_dt = date(2026, 10, 16)
    items = {
        "YARN": ItemSnapshot(item_id="YARN", sku="YARN", name="Raw Yarn", uom="kg"),
        "CLOTH": ItemSnapshot(item_id="CLOTH", sku="CLOTH", name="Woven Cloth", uom="m"),
        "DYE": ItemSnapshot(item_id="DYE", sku="DYE", name="Chemical Dye", uom="l"),
    }
    boms = {
        "CLOTH": BOMSnapshot(
            bom_id="BOM-1",
            output_item_id="CLOTH",
            output_quantity=1.0,
            components=[
                BOMComponentSnapshot(component_item_id="YARN", qty_per_output=1.5),
                BOMComponentSnapshot(component_item_id="DYE", qty_per_output=0.1),
            ],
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
    orders = [
        ProductionOrderSnapshot(
            order_id="ORD-1",
            number="MO-001",
            output_item_id="CLOTH",
            quantity=60.0,
            remaining_qty=60.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=1,
            status="planned",
        ),
        ProductionOrderSnapshot(
            order_id="ORD-2",
            number="MO-002",
            output_item_id="CLOTH",
            quantity=40.0,
            remaining_qty=40.0,
            production_line_id="LINE-1",
            planned_start_date=start_dt,
            planned_end_date=start_dt,
            priority=2,
            status="planned",
        ),
    ]
    supply = [
        SupplyLineSnapshot(
            line_id="SL-1",
            po_id="PO-1",
            po_number="PO-1",
            supplier_id="SUPP-1",
            item_id="YARN",
            ordered_qty=200.0,
            open_qty=200.0,
            expected_date=date(2026, 10, 18),
            unit_price=50.0,
        ),
        SupplyLineSnapshot(
            line_id="SL-2",
            po_id="PO-2",
            po_number="PO-2",
            supplier_id="SUPP-2",
            item_id="DYE",
            ordered_qty=20.0,
            open_qty=20.0,
            expected_date=date(2026, 10, 17),
            unit_price=120.0,
        ),
    ]
    return SnapshotData(
        as_of=datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        start_date=start_dt,
        content_hash="sha256:gt14hash",
        org_id="org-test",
        items=items,
        opening_stocks={"YARN": 50.0, "CLOTH": 0.0, "DYE": 5.0},
        stock_policies={
            "YARN": StockPolicySnapshot(item_id="YARN", safety_stock=20.0),
            "CLOTH": StockPolicySnapshot(item_id="CLOTH", safety_stock=0.0),
            "DYE": StockPolicySnapshot(item_id="DYE", safety_stock=2.0),
        },
        supply_lines=supply,
        boms=boms,
        production_orders=orders,
        production_lines=lines,
        suppliers={"SUPP-1": "Supplier 1", "SUPP-2": "Supplier 2"},
        catalogue=[
            SupplierCatalogueSnapshot(
                supplier_id="SUPP-1",
                item_id="YARN",
                unit_price=50.0,
                lead_time_days=3,
            )
        ],
        org_working_days=[0, 1, 2, 3, 4, 5, 6],
        org_holidays=[],
    )


def test_gt_14_determinism_20_runs() -> None:
    """GT-14: 20 repeated runs give identical result_hash and input_hash."""
    snapshot = _build_test_snapshot()
    scenario = ScenarioDefinition(
        name="GT-14 Scenario",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
        modifications=[
            ScenarioModification(
                type=ModificationType.SUPPLIER_DELAY,
                supplier_id="SUPP-1",
                delay_days=2,
            )
        ],
    )

    first_result = simulate(snapshot, scenario)
    expected_input_hash = first_result.input_hash
    expected_result_hash = first_result.result_hash

    for _ in range(19):
        res = simulate(snapshot, scenario)
        assert res.input_hash == expected_input_hash
        assert res.result_hash == expected_result_hash


def test_gt_14_shuffled_inputs() -> None:
    """GT-14: Shuffled input order produces identical result_hash."""
    base_snap = _build_test_snapshot()
    scenario = ScenarioDefinition(
        name="GT-14 Shuffled",
        horizon_days=7,
        options=ScenarioOptions(demand_source=DemandSource.ORDERS_ONLY),
    )

    ref_res = simulate(base_snap, scenario)

    # Shuffle supply lines and orders
    shuffled_lines = list(base_snap.supply_lines)
    random.shuffle(shuffled_lines)
    shuffled_orders = list(base_snap.production_orders)
    random.shuffle(shuffled_orders)

    shuffled_snap = SnapshotData(
        as_of=base_snap.as_of,
        start_date=base_snap.start_date,
        content_hash=base_snap.content_hash,
        org_id=base_snap.org_id,
        items=base_snap.items,
        opening_stocks=base_snap.opening_stocks,
        stock_policies=base_snap.stock_policies,
        supply_lines=shuffled_lines,
        boms=base_snap.boms,
        production_orders=shuffled_orders,
        production_lines=base_snap.production_lines,
        suppliers=base_snap.suppliers,
        catalogue=base_snap.catalogue,
        org_working_days=base_snap.org_working_days,
        org_holidays=base_snap.org_holidays,
    )

    shuffled_res = simulate(shuffled_snap, scenario)
    assert shuffled_res.result_hash == ref_res.result_hash
