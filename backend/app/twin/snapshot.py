"""Snapshot builder: builds immutable operational snapshot from database (Phase 1 §9.2)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engines.twin.hasher import compute_hash
from app.engines.twin.types import (
    BOMComponentSnapshot,
    BOMSnapshot,
    ForecastSnapshot,
    ItemSnapshot,
    ProductionLineSnapshot,
    ProductionOrderSnapshot,
    SnapshotData,
    StockPolicySnapshot,
    SupplierCatalogueSnapshot,
    SupplierHistorySnapshot,
    SupplyLineSnapshot,
)
from app.forecasting.models import ForecastModel, ForecastValue
from app.inventory.models import InventoryBalance, Item, StockPolicy
from app.procurement.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
    SupplierDelivery,
    SupplierItem,
)
from app.production.models import (
    Bom,
    BomLine,
    ProductionLine,
    ProductionOrder,
    ProductionOrderMaterial,
)


async def build_snapshot(
    db: AsyncSession,
    org_id: uuid.UUID,
    as_of: datetime | None = None,
) -> SnapshotData:
    """Build immutable snapshot for tenant from current database state (§9.2)."""
    now_dt = as_of or datetime.now(UTC)
    start_dt = (now_dt + timedelta(days=1)).date()

    # 1. Items
    items_stmt = select(Item).where(Item.org_id == org_id, Item.is_active.is_(True))
    items_res = (await db.execute(items_stmt)).scalars().all()
    items: dict[str, ItemSnapshot] = {
        str(it.id): ItemSnapshot(
            item_id=str(it.id),
            sku=it.sku,
            name=it.name,
            uom=it.base_uom.code if hasattr(it, "base_uom") and it.base_uom else "unit",
            category_id=str(it.category_id) if it.category_id else None,
            is_active=it.is_active,
        )
        for it in items_res
    }

    # 2. Opening stock (pooled on_hand across warehouses)
    balances_stmt = select(InventoryBalance).where(InventoryBalance.org_id == org_id)
    balances_res = (await db.execute(balances_stmt)).scalars().all()
    opening_stocks: dict[str, float] = {item_id: 0.0 for item_id in items}
    for bal in balances_res:
        it_key = str(bal.item_id)
        if it_key in opening_stocks:
            opening_stocks[it_key] += float(bal.on_hand)

    # 3. Stock policies
    policies_stmt = select(StockPolicy).where(StockPolicy.org_id == org_id)
    policies_res = (await db.execute(policies_stmt)).scalars().all()
    stock_policies: dict[str, StockPolicySnapshot] = {}
    for pol in policies_res:
        it_key = str(pol.item_id)
        if it_key in items:
            curr = stock_policies.get(
                it_key, StockPolicySnapshot(item_id=it_key, safety_stock=0.0, reorder_level=0.0)
            )
            stock_policies[it_key] = StockPolicySnapshot(
                item_id=it_key,
                safety_stock=curr.safety_stock + float(pol.safety_stock),
                reorder_level=curr.reorder_level + float(pol.reorder_level),
                max_stock=(curr.max_stock or 0.0) + float(pol.max_stock)
                if pol.max_stock
                else curr.max_stock,
                reorder_qty=float(pol.reorder_qty) if pol.reorder_qty else curr.reorder_qty,
            )

    # 4. Open supply lines
    # POs with status in approved, ordered, partially_received
    po_stmt = (
        select(PurchaseOrderLine, PurchaseOrder)
        .join(PurchaseOrder, PurchaseOrderLine.po_id == PurchaseOrder.id)
        .where(
            PurchaseOrder.org_id == org_id,
            PurchaseOrder.status.in_(["approved", "ordered", "partially_received"]),
        )
    )
    po_res = (await db.execute(po_stmt)).all()
    supply_lines: list[SupplyLineSnapshot] = []
    for line, po in po_res:
        it_key = str(line.item_id)
        open_q = float(line.qty_ordered) - float(line.qty_received or 0.0)
        if open_q > 1e-6 and it_key in items:
            supply_lines.append(
                SupplyLineSnapshot(
                    line_id=str(line.id),
                    po_id=str(po.id),
                    po_number=po.po_number,
                    supplier_id=str(po.supplier_id),
                    item_id=it_key,
                    ordered_qty=float(line.qty_ordered),
                    open_qty=open_q,
                    expected_date=line.expected_date or (start_dt + timedelta(days=7)),
                    unit_price=float(line.unit_price),
                    is_virtual=False,
                )
            )

    # 5. Production orders
    mo_stmt = select(ProductionOrder).where(
        ProductionOrder.org_id == org_id,
        ProductionOrder.status.in_(["planned", "released", "in_progress"]),
    )
    mo_res = (await db.execute(mo_stmt)).scalars().all()
    production_orders: list[ProductionOrderSnapshot] = []
    for mo in mo_res:
        it_key = str(mo.item_id)
        rem_q = float(mo.quantity) - float(mo.quantity_completed or 0.0)
        if rem_q > 1e-6:
            # Query reservations
            mat_stmt = select(ProductionOrderMaterial).where(
                ProductionOrderMaterial.production_order_id == mo.id
            )
            mats = (await db.execute(mat_stmt)).scalars().all()
            resv_map = {
                str(m.item_id): float(m.reserved_qty or 0.0)
                for m in mats
                if float(m.reserved_qty or 0.0) > 0.0
            }
            mo_status_val = mo.status.value if hasattr(mo.status, "value") else str(mo.status)
            production_orders.append(
                ProductionOrderSnapshot(
                    order_id=str(mo.id),
                    number=mo.number,
                    output_item_id=it_key,
                    quantity=float(mo.quantity),
                    remaining_qty=rem_q,
                    production_line_id=str(mo.line_id) if mo.line_id else "line-default",
                    planned_start_date=mo.planned_start or start_dt,
                    planned_end_date=mo.planned_end or (start_dt + timedelta(days=5)),
                    priority=mo.priority or 1,
                    status=mo_status_val,
                    reserved_materials=resv_map,
                )
            )

    # 6. BOMs
    bom_stmt = select(Bom).where(Bom.org_id == org_id, Bom.is_active.is_(True))
    bom_res = (await db.execute(bom_stmt)).scalars().all()
    boms: dict[str, BOMSnapshot] = {}
    for b in bom_res:
        lines_stmt = select(BomLine).where(BomLine.bom_id == b.id)
        b_lines = (await db.execute(lines_stmt)).scalars().all()
        comp_snaps = [
            BOMComponentSnapshot(
                component_item_id=str(bl.component_item_id),
                qty_per_output=float(bl.qty_per_output),
                scrap_pct=float(bl.scrap_pct or 0.0),
            )
            for bl in b_lines
        ]
        boms[str(b.item_id)] = BOMSnapshot(
            bom_id=str(b.id),
            output_item_id=str(b.item_id),
            output_quantity=float(b.output_quantity or 1.0),
            components=comp_snaps,
        )

    # 7. Production lines
    lines_stmt = select(ProductionLine).where(
        ProductionLine.org_id == org_id, ProductionLine.is_active.is_(True)
    )
    lines_res = (await db.execute(lines_stmt)).scalars().all()
    prod_lines: dict[str, ProductionLineSnapshot] = {}
    for pl in lines_res:
        prod_lines[str(pl.id)] = ProductionLineSnapshot(
            line_id=str(pl.id),
            name=pl.name,
            capacity_per_day=float(pl.capacity_units_per_day or 100.0),
            working_days=pl.working_days if pl.working_days else [1, 2, 3, 4, 5, 6],
            holidays=[],
        )
    if not prod_lines:
        prod_lines["line-default"] = ProductionLineSnapshot(
            line_id="line-default",
            name="Default Production Line",
            capacity_per_day=100.0,
            working_days=[1, 2, 3, 4, 5, 6],
            holidays=[],
        )

    # 8. Suppliers & catalogue
    supp_stmt = select(Supplier).where(Supplier.org_id == org_id, Supplier.is_active.is_(True))
    supp_res = (await db.execute(supp_stmt)).scalars().all()
    suppliers_map: dict[str, str] = {str(s.id): s.name for s in supp_res}

    cat_stmt = select(SupplierItem).where(
        SupplierItem.org_id == org_id, SupplierItem.is_active.is_(True)
    )
    cat_res = (await db.execute(cat_stmt)).scalars().all()
    catalogue: list[SupplierCatalogueSnapshot] = [
        SupplierCatalogueSnapshot(
            supplier_id=str(ci.supplier_id),
            item_id=str(ci.item_id),
            unit_price=float(ci.unit_price),
            lead_time_days=ci.lead_time_days or 7,
            min_order_qty=float(ci.moq_base or 1.0),
            order_multiple=float(ci.order_multiple_base or 1.0),
            weekly_capacity=float(ci.capacity_per_week_base) if ci.capacity_per_week_base else None,
            is_preferred=ci.is_preferred or False,
        )
        for ci in cat_res
        if str(ci.item_id) in items
    ]

    # 9. Supplier history
    hist_stmt = select(SupplierDelivery).where(SupplierDelivery.org_id == org_id)
    hist_res = (await db.execute(hist_stmt)).scalars().all()
    supp_history: dict[str, SupplierHistorySnapshot] = {}
    # group by supplier
    delivs_by_supp: dict[str, list[SupplierDelivery]] = {}
    for sd in hist_res:
        delivs_by_supp.setdefault(str(sd.supplier_id), []).append(sd)

    for sid, d_list in delivs_by_supp.items():
        cnt = len(d_list)
        ot_count = sum(1 for d in d_list if (d.lateness_days or 0) <= 0)
        ot_rate = ot_count / cnt if cnt > 0 else None
        lats = sorted([d.lateness_days or 0 for d in d_list])
        med_lat = float(lats[cnt // 2]) if cnt > 0 else None
        supp_history[sid] = SupplierHistorySnapshot(
            supplier_id=sid,
            delivery_count=cnt,
            on_time_rate=round(ot_rate, 2) if ot_rate is not None else None,
            median_lateness_days=med_lat,
            lateness_samples=lats,
        )

    # 10. Forecasts (active models)
    fc_stmt = select(ForecastModel).where(
        ForecastModel.org_id == org_id, ForecastModel.is_active.is_(True)
    )
    fc_models = (await db.execute(fc_stmt)).scalars().all()
    forecasts: dict[str, ForecastSnapshot] = {}
    for fcm in fc_models:
        it_key = str(fcm.item_id)
        val_stmt = select(ForecastValue).where(ForecastValue.forecast_model_id == fcm.id)
        vals = (await db.execute(val_stmt)).scalars().all()
        pts: dict[str, float] = {}
        for v in vals:
            iso_yr, iso_wk, _ = v.period_start.isocalendar()
            pts[f"{iso_yr}-W{iso_wk:02d}"] = float(v.point)
        forecasts[it_key] = ForecastSnapshot(
            item_id=it_key,
            weekly_points=pts,
            tier=fcm.confidence_tier or "MEDIUM",
        )

    # Content hash
    canonical_payload = {
        "org_id": str(org_id),
        "as_of": now_dt.isoformat(),
        "item_count": len(items),
        "order_count": len(production_orders),
        "opening_stocks": {k: round(v, 4) for k, v in sorted(opening_stocks.items())},
    }
    content_hash = compute_hash(canonical_payload)

    return SnapshotData(
        as_of=now_dt,
        start_date=start_dt,
        content_hash=content_hash,
        org_id=str(org_id),
        items=items,
        opening_stocks=opening_stocks,
        stock_policies=stock_policies,
        supply_lines=supply_lines,
        boms=boms,
        production_orders=production_orders,
        production_lines=prod_lines,
        suppliers=suppliers_map,
        catalogue=catalogue,
        supplier_history=supp_history,
        forecasts=forecasts,
        org_working_days=[0, 1, 2, 3, 4, 5],
        org_holidays=[],
    )
