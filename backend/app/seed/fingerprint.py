"""Content hash of an organisation's business data (DATA-01 reproducibility check).

Rows are reduced to their business content (codes, SKUs, document numbers, dates,
quantities, prices, statuses) with ids and wall-clock timestamps left out, sorted, and
hashed as canonical JSON. Two runs of the generator with the same seed, length and end date
must produce the same hash.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.inventory.models import Category, InventoryBalance, Item, StockTransaction, Uom, Warehouse
from app.procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    Quotation,
    QuotationLine,
    Supplier,
    SupplierDelivery,
    SupplierItem,
    SupplierPriceHistory,
)
from app.production.models import (
    Bom,
    BomLine,
    Holiday,
    ProductionLine,
    ProductionOrder,
    ProductionOrderMaterial,
)


def _v(value: Any) -> Any:
    if isinstance(value, Decimal):
        return f"{value:.4f}"
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    return value


async def _all(db: AsyncSession, model: Any, org_id: uuid.UUID) -> list[Any]:
    return list((await db.execute(select(model).where(model.org_id == org_id))).scalars())


async def fingerprint(db: AsyncSession, org_id: uuid.UUID) -> tuple[str, dict[str, int]]:
    items = {i.id: i for i in await _all(db, Item, org_id)}
    sku = {i.id: i.sku for i in items.values()}
    uom = {u.id: u.code for u in (await db.execute(select(Uom))).scalars()}
    wh = {w.id: w.code for w in await _all(db, Warehouse, org_id)}
    sup = {s.id: s.code for s in await _all(db, Supplier, org_id)}
    cats = {c.id: c for c in await _all(db, Category, org_id)}
    lines = {ln.id: ln.code for ln in await _all(db, ProductionLine, org_id)}
    po_no = {p.id: p.po_number for p in await _all(db, PurchaseOrder, org_id)}
    po_lines = await _all(db, PurchaseOrderLine, org_id)
    po_line_key = {ln.id: (po_no[ln.po_id], ln.line_no) for ln in po_lines}
    grn_no = {g.id: g.grn_number for g in await _all(db, GoodsReceipt, org_id)}
    order_no = {o.id: o.number for o in await _all(db, ProductionOrder, org_id)}
    boms = {b.id: (sku[b.item_id], b.version) for b in await _all(db, Bom, org_id)}

    def cat_path(cid: uuid.UUID | None) -> str | None:
        parts = []
        while cid is not None and cid in cats:
            parts.append(cats[cid].name)
            cid = cats[cid].parent_id
        return " / ".join(reversed(parts)) or None

    def rows(objs: list[Any], fields: list[str], **mapped: Any) -> list[list[Any]]:
        out = []
        for o in objs:
            row = [_v(getattr(o, f)) for f in fields]
            row += [fn(o) for _, fn in sorted(mapped.items())]
            out.append(row)
        return sorted(out, key=lambda r: json.dumps(r, default=str))

    data: dict[str, list[list[Any]]] = {
        "items": rows(
            list(items.values()),
            ["sku", "name", "item_type", "standard_cost", "data_source", "is_active"],
            uom=lambda o: uom[o.base_uom_id],
            category=lambda o: cat_path(o.category_id),
        ),
        "warehouses": rows(await _all(db, Warehouse, org_id), ["code", "name", "data_source"]),
        "suppliers": rows(
            await _all(db, Supplier, org_id),
            [
                "code",
                "name",
                "gstin",
                "payment_terms_days",
                "default_lead_time_days",
                "data_source",
            ],
        ),
        "supplier_items": rows(
            await _all(db, SupplierItem, org_id),
            [
                "unit_price",
                "moq_base",
                "order_multiple_base",
                "lead_time_days",
                "is_preferred",
                "valid_from",
                "version",
            ],
            supplier=lambda o: sup[o.supplier_id],
            sku=lambda o: sku[o.item_id],
        ),
        "price_history": rows(
            await _all(db, SupplierPriceHistory, org_id),
            ["unit_price", "effective_date", "source"],
            supplier=lambda o: sup[o.supplier_id],
            sku=lambda o: sku[o.item_id],
        ),
        "production_lines": rows(
            await _all(db, ProductionLine, org_id),
            ["code", "capacity_units_per_day", "working_days", "data_source"],
        ),
        "holidays": rows(await _all(db, Holiday, org_id), ["date", "name"]),
        "boms": rows(
            await _all(db, Bom, org_id),
            ["version", "output_quantity", "is_active", "data_source"],
            sku=lambda o: sku[o.item_id],
        ),
        "bom_lines": rows(
            await _all(db, BomLine, org_id),
            ["line_no", "qty_per_output", "scrap_pct"],
            bom=lambda o: list(boms[o.bom_id]),
            component=lambda o: sku[o.component_item_id],
        ),
        "production_orders": rows(
            await _all(db, ProductionOrder, org_id),
            [
                "number",
                "quantity",
                "quantity_completed",
                "planned_start",
                "planned_end",
                "priority",
                "status",
                "data_source",
            ],
            sku=lambda o: sku[o.item_id],
            line=lambda o: lines[o.line_id],
            warehouse=lambda o: wh[o.warehouse_id],
        ),
        "production_materials": rows(
            await _all(db, ProductionOrderMaterial, org_id),
            ["qty_per_unit", "gross_qty", "reserved_qty", "issued_qty"],
            order=lambda o: order_no[o.production_order_id],
            sku=lambda o: sku[o.item_id],
        ),
        "purchase_orders": rows(
            await _all(db, PurchaseOrder, org_id),
            [
                "po_number",
                "status",
                "order_date",
                "expected_date",
                "total_amount",
                "short_closed",
                "data_source",
            ],
            supplier=lambda o: sup[o.supplier_id],
        ),
        "purchase_order_lines": rows(
            po_lines,
            [
                "line_no",
                "qty_ordered",
                "qty_received",
                "qty_accepted",
                "qty_rejected",
                "qty_cancelled",
                "unit_price",
                "promised_date",
                "expected_date",
            ],
            po=lambda o: po_no[o.po_id],
            sku=lambda o: sku[o.item_id],
        ),
        "goods_receipts": rows(
            await _all(db, GoodsReceipt, org_id),
            ["grn_number", "receipt_date", "delivery_note_ref", "data_source"],
            po=lambda o: po_no[o.po_id],
        ),
        "goods_receipt_lines": rows(
            await _all(db, GoodsReceiptLine, org_id),
            ["qty_received", "qty_accepted", "qty_rejected", "rejection_reason"],
            grn=lambda o: grn_no[o.grn_id],
            po_line=lambda o: list(po_line_key[o.po_line_id]),
            warehouse=lambda o: wh[o.warehouse_id],
        ),
        "supplier_deliveries": rows(
            await _all(db, SupplierDelivery, org_id),
            [
                "promised_date",
                "first_receipt_date",
                "completed_date",
                "lateness_days",
                "qty_ordered",
                "qty_accepted",
                "qty_rejected",
                "closed",
            ],
            po_line=lambda o: list(po_line_key[o.po_line_id]),
        ),
        "quotations": rows(
            await _all(db, Quotation, org_id),
            ["number", "quote_date", "valid_until", "status", "data_source"],
            supplier=lambda o: sup[o.supplier_id],
        ),
        "quotation_lines": rows(
            await _all(db, QuotationLine, org_id),
            ["line_no", "quantity", "uom_factor", "unit_price", "unit_price_base"],
            sku=lambda o: sku[o.item_id],
        ),
        "stock_transactions": rows(
            await _all(db, StockTransaction, org_id),
            [
                "occurred_at",
                "txn_type",
                "direction",
                "quantity",
                "balance_after",
                "unit_cost",
                "reference_type",
                "reason_code",
                "data_source",
            ],
            sku=lambda o: sku[o.item_id],
            warehouse=lambda o: wh[o.warehouse_id],
        ),
        "balances": rows(
            await _all(db, InventoryBalance, org_id),
            ["on_hand", "reserved"],
            sku=lambda o: sku[o.item_id],
            warehouse=lambda o: wh[o.warehouse_id],
        ),
    }
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return digest, {k: len(v) for k, v in data.items()}
