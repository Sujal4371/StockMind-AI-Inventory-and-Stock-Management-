"""Goods receipts (GRNs): the only way purchased stock enters inventory.

One receipt is one database transaction: the PO and its lines are locked, every line is
validated (nothing is posted if any line fails), accepted quantities are posted to the stock
ledger at the PO price, rejected quantities are recorded but never stocked, the PO status
and supplier delivery records are updated, and the overdue alert is re-evaluated.
Receipts need an Idempotency-Key, so a retried request can't receive the goods twice.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.service import evaluate_po_overdue
from app.core import idempotency
from app.core.crud import field_error, get_owned, org_timezone, org_today, run_with_retry
from app.core.dbtypes import DataSource, q4
from app.core.deps import PageParams, Principal, require_permission
from app.core.errors import AppError
from app.core.numbering import next_number
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import Movement, load_items, load_warehouses, post_movements
from app.inventory.models import TxnType
from app.inventory.views import item_ref, warehouse_ref
from app.platform.audit import record_audit
from app.procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    POStatus,
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
    SupplierDelivery,
)
from app.procurement.purchase_orders import (
    OPEN_FOR_RECEIPT,
    open_qty,
    org_settings,
    po_lines,
    record_status,
)
from app.procurement.schemas import ReceiptIn, ReceiptLineOut, ReceiptOut
from app.procurement.suppliers import supplier_ref

router = APIRouter(prefix="/procurement", tags=["Procurement: goods receipts"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
REF_TYPE = "goods_receipt"


async def receive(
    db: AsyncSession,
    principal: Principal,
    po: PurchaseOrder,
    data: ReceiptIn,
    *,
    today: date | None = None,
    data_source: DataSource = DataSource.MANUAL,
) -> GoodsReceipt:
    """Post a goods receipt against a locked PO. The caller commits."""
    org_id = po.org_id
    real_today = await org_today(db, org_id)
    if today is not None and today > real_today:
        raise field_error(["receipt_date"], "Can't receive on a future date.")
    today = today or real_today
    if po.status not in OPEN_FOR_RECEIPT:
        raise AppError(
            409,
            "INVALID_TRANSITION",
            f"{po.po_number} is {po.status.value.replace('_', ' ')}; goods can be received "
            "only against an ordered PO.",
            {"status": po.status.value, "action": "receive"},
        )
    receipt_date = data.receipt_date or today
    if receipt_date > today:
        raise field_error(["receipt_date"], "The receipt date can't be in the future.")
    if po.order_date and receipt_date < po.order_date:
        raise field_error(["receipt_date"], "Goods can't arrive before the PO was placed.")
    wh = (await load_warehouses(db, org_id, [data.warehouse_id])).get(data.warehouse_id)
    if wh is None:
        raise field_error(["warehouse_id"], "Unknown warehouse.", "NOT_FOUND")
    if not wh.is_active:
        raise AppError(409, "WAREHOUSE_INACTIVE", f"{wh.code} is inactive.")

    tolerance = (await org_settings(db, org_id)).over_receipt_tolerance_pct
    lines = {ln.id: ln for ln in (await po_lines(db, org_id, [po.id], for_update=True))[po.id]}
    for i, rl in enumerate(data.lines):
        line = lines.get(rl.po_line_id)
        if line is None:
            raise field_error(
                ["lines", i, "po_line_id"], "This line isn't on the purchase order.", "NOT_FOUND"
            )
        allowed = q4((line.qty_ordered - line.qty_cancelled) * (1 + tolerance / Decimal(100)))
        if line.qty_accepted + rl.qty_accepted > allowed:
            room = max(Decimal(0), allowed - line.qty_accepted)
            raise AppError(
                409,
                "OVER_RECEIPT",
                f"Line {line.line_no}: accepting {rl.qty_accepted:.4f} would exceed the "
                f"ordered quantity; at most {room:.4f} more can be accepted.",
                {
                    "line_no": line.line_no,
                    "open": f"{open_qty(line):.4f}",
                    "max_acceptable": f"{room:.4f}",
                    "tolerance_pct": f"{tolerance:.2f}",
                },
            )

    grn = GoodsReceipt(
        org_id=org_id,
        grn_number=await next_number(db, org_id, "goods_receipt", receipt_date),
        po_id=po.id,
        receipt_date=receipt_date,
        delivery_note_ref=data.delivery_note_ref,
        notes=data.notes,
        received_by=principal.user_id,
        data_source=data_source,
    )
    db.add(grn)
    await db.flush()

    # A back-dated receipt is placed at noon (organisation time) on its receipt date.
    occurred_at = (
        None
        if receipt_date == real_today
        else datetime.combine(receipt_date, time(12, 0), tzinfo=await org_timezone(db, org_id))
    )
    movements: list[Movement] = []
    accepted_lines: list[uuid.UUID] = []
    for rl in data.lines:
        line = lines[rl.po_line_id]
        if rl.qty_accepted > 0:
            movements.append(
                Movement(
                    line.item_id,
                    wh.id,
                    TxnType.PURCHASE_RECEIPT,
                    rl.qty_accepted,
                    occurred_at=occurred_at,
                    unit_cost=line.unit_price,
                    reference_type=REF_TYPE,
                    reference_id=grn.id,
                    notes=f"{grn.grn_number} for {po.po_number} line {line.line_no}",
                    data_source=data_source,
                )
            )
            accepted_lines.append(line.id)
    txn_by_line: dict[uuid.UUID, uuid.UUID] = {}
    if movements:
        result = await post_movements(db, org_id, principal.user_id, movements, allow_inactive=True)
        txn_by_line = {
            lid: t.id for lid, t in zip(accepted_lines, result.transactions, strict=True)
        }

    deliveries = {
        d.po_line_id: d
        for d in (
            await db.execute(
                select(SupplierDelivery)
                .where(
                    SupplierDelivery.org_id == org_id,
                    SupplierDelivery.po_line_id.in_([rl.po_line_id for rl in data.lines]),
                )
                .with_for_update()
            )
        ).scalars()
    }
    for rl in data.lines:
        line = lines[rl.po_line_id]
        line.qty_received = q4(line.qty_received + rl.qty_received)
        line.qty_accepted = q4(line.qty_accepted + rl.qty_accepted)
        line.qty_rejected = q4(line.qty_rejected + rl.qty_rejected)
        db.add(
            GoodsReceiptLine(
                org_id=org_id,
                grn_id=grn.id,
                po_line_id=line.id,
                item_id=line.item_id,
                warehouse_id=wh.id,
                qty_received=rl.qty_received,
                qty_accepted=rl.qty_accepted,
                qty_rejected=rl.qty_rejected,
                rejection_reason=(rl.rejection_reason or "").strip() or None,
                stock_transaction_id=txn_by_line.get(line.id),
            )
        )
        d = deliveries.get(line.id)
        if d is not None:
            if d.first_receipt_date is None:
                d.first_receipt_date = receipt_date
                d.lateness_days = (receipt_date - d.promised_date).days
            d.qty_accepted = q4(d.qty_accepted + rl.qty_accepted)
            d.qty_rejected = q4(d.qty_rejected + rl.qty_rejected)
            if open_qty(line) <= 0:
                d.closed = True
                d.completed_date = receipt_date

    complete = all(open_qty(ln) <= 0 for ln in lines.values())
    target = POStatus.RECEIVED if complete else POStatus.PARTIALLY_RECEIVED
    if target != po.status:
        await record_status(db, principal, po, target, grn.grn_number)
    po.version += 1
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="goods_receipt.create",
        entity_type="goods_receipt",
        entity_id=grn.id,
        after={
            "grn_number": grn.grn_number,
            "po_number": po.po_number,
            "warehouse": wh.code,
            "receipt_date": receipt_date.isoformat(),
            "lines": [
                {
                    "line_no": lines[rl.po_line_id].line_no,
                    "accepted": f"{rl.qty_accepted:.4f}",
                    "rejected": f"{rl.qty_rejected:.4f}",
                }
                for rl in data.lines
            ],
        },
    )
    await db.flush()
    await evaluate_po_overdue(db, org_id, today, [po.id])
    return grn


async def receipts_out(
    db: AsyncSession, org_id: uuid.UUID, grns: list[GoodsReceipt]
) -> list[ReceiptOut]:
    if not grns:
        return []
    lines_by_grn: dict[uuid.UUID, list[GoodsReceiptLine]] = {g.id: [] for g in grns}
    rows = (
        await db.execute(
            select(GoodsReceiptLine, PurchaseOrderLine.line_no)
            .join(
                PurchaseOrderLine,
                and_(
                    PurchaseOrderLine.id == GoodsReceiptLine.po_line_id,
                    PurchaseOrderLine.org_id == org_id,
                ),
            )
            .where(
                GoodsReceiptLine.org_id == org_id,
                GoodsReceiptLine.grn_id.in_(list(lines_by_grn)),
            )
            .order_by(PurchaseOrderLine.line_no)
        )
    ).all()
    line_nos: dict[uuid.UUID, int] = {}
    for gl, no in rows:
        lines_by_grn[gl.grn_id].append(gl)
        line_nos[gl.id] = no
    items = await load_items(db, org_id, {gl.item_id for gl, _ in rows})
    whs = await load_warehouses(db, org_id, {gl.warehouse_id for gl, _ in rows})
    pos = {
        p.id: p
        for p in (
            await db.execute(
                select(PurchaseOrder).where(
                    PurchaseOrder.org_id == org_id,
                    PurchaseOrder.id.in_({g.po_id for g in grns}),
                )
            )
        ).scalars()
    }
    suppliers = {
        s.id: s
        for s in (
            await db.execute(
                select(Supplier).where(
                    Supplier.org_id == org_id,
                    Supplier.id.in_({p.supplier_id for p in pos.values()}),
                )
            )
        ).scalars()
    }
    return [
        ReceiptOut(
            id=g.id,
            grn_number=g.grn_number,
            po_id=g.po_id,
            po_number=pos[g.po_id].po_number,
            supplier=supplier_ref(suppliers[pos[g.po_id].supplier_id]),
            receipt_date=g.receipt_date,
            delivery_note_ref=g.delivery_note_ref,
            notes=g.notes,
            received_by=g.received_by,
            data_source=g.data_source,
            created_at=g.created_at,
            lines=[
                ReceiptLineOut(
                    id=gl.id,
                    po_line_id=gl.po_line_id,
                    line_no=line_nos[gl.id],
                    item=item_ref(items[gl.item_id]),
                    warehouse=warehouse_ref(whs[gl.warehouse_id]),
                    qty_received=gl.qty_received,
                    qty_accepted=gl.qty_accepted,
                    qty_rejected=gl.qty_rejected,
                    rejection_reason=gl.rejection_reason,
                    stock_transaction_id=gl.stock_transaction_id,
                )
                for gl in lines_by_grn[g.id]
            ],
        )
        for g in grns
    ]


@router.post(
    "/purchase-orders/{po_id}/receipts",
    response_model=ReceiptOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Receive goods against an ordered PO (requires Idempotency-Key)",
)
async def create_receipt(
    po_id: uuid.UUID,
    data: ReceiptIn,
    request: Request,
    principal: Principal = Depends(require_permission(Permission.GRN_POST)),
    db: AsyncSession = Depends(get_db),
) -> Any:
    org_id = principal.org_id

    async def work() -> Any:
        claim = await idempotency.claim(
            db,
            request,
            org_id=org_id,
            user_id=principal.user_id,
            body={"po_id": str(po_id), **data.model_dump(mode="json")},
            required=True,
        )
        if claim and claim.replay:
            return claim.replay
        po = await get_owned(db, PurchaseOrder, org_id, po_id, "Purchase order", for_update=True)
        grn = await receive(db, principal, po, data)
        await db.flush()
        await db.refresh(grn)
        body = (await receipts_out(db, org_id, [grn]))[0].model_dump(mode="json")
        await idempotency.store_response(
            db, claim, org_id=org_id, user_id=principal.user_id, status_code=201, body=body
        )
        await db.commit()
        return JSONResponse(body, status_code=201)

    return await run_with_retry(db, work)


@router.get(
    "/receipts", response_model=Page[ReceiptOut], responses=_ERRORS, summary="Goods receipts"
)
async def list_receipts(
    page: PageParams = Depends(),
    po_id: uuid.UUID | None = None,
    supplier_id: uuid.UUID | None = None,
    item_id: uuid.UUID | None = None,
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    principal: Principal = Depends(require_permission(Permission.PO_READ)),
    db: AsyncSession = Depends(get_db),
) -> Page[ReceiptOut]:
    org_id = principal.org_id
    conditions: list[Any] = [GoodsReceipt.org_id == org_id]
    if po_id:
        conditions.append(GoodsReceipt.po_id == po_id)
    if supplier_id:
        conditions.append(
            GoodsReceipt.po_id.in_(
                select(PurchaseOrder.id).where(
                    PurchaseOrder.org_id == org_id, PurchaseOrder.supplier_id == supplier_id
                )
            )
        )
    if item_id:
        conditions.append(
            GoodsReceipt.id.in_(
                select(GoodsReceiptLine.grn_id).where(
                    GoodsReceiptLine.org_id == org_id, GoodsReceiptLine.item_id == item_id
                )
            )
        )
    if date_from:
        conditions.append(GoodsReceipt.receipt_date >= date_from)
    if date_to:
        conditions.append(GoodsReceipt.receipt_date <= date_to)
    total = (
        await db.execute(select(func.count()).select_from(GoodsReceipt).where(*conditions))
    ).scalar_one()
    grns = list(
        (
            await db.execute(
                select(GoodsReceipt)
                .where(*conditions)
                .order_by(GoodsReceipt.receipt_date.desc(), GoodsReceipt.grn_number.desc())
                .offset(page.offset)
                .limit(page.page_size)
            )
        ).scalars()
    )
    return Page.build(await receipts_out(db, org_id, grns), total, page)


@router.get(
    "/receipts/{grn_id}", response_model=ReceiptOut, responses=_ERRORS, summary="One receipt"
)
async def get_receipt(
    grn_id: uuid.UUID,
    principal: Principal = Depends(require_permission(Permission.PO_READ)),
    db: AsyncSession = Depends(get_db),
) -> ReceiptOut:
    grn = await get_owned(db, GoodsReceipt, principal.org_id, grn_id, "Goods receipt")
    return (await receipts_out(db, principal.org_id, [grn]))[0]
