"""Purchase orders: draft → pending approval → approved → ordered → (partially) received.

    draft ──submit──▶ pending_approval ──approve──▶ approved ──mark-ordered──▶ ordered
      ▲                   │ reject (back to draft)                              │ receipts
      └───────────────────┘                                 partially_received ◀┘
    cancel: from draft, pending approval, approved, or ordered with nothing received
    close-short: partially_received → received (the rest is cancelled)

Business rules enforced here, never by the client:
- prices come from the request or the supplier's catalogue; with neither, the PO is refused
  (PRICE_UNKNOWN): StockMind never invents a price;
- approval needs `po.approve`, and above the organisation's threshold `po.approve.high_value`;
- the approver can't be the creator (separation of duties) unless the organisation allows
  self-approval, and then only for an admin who writes a comment;
- "mark ordered" records that the PO was sent to the supplier outside StockMind. StockMind
  never contacts suppliers or places orders itself.
Every status change is appended to po_status_history and the audit log.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.models import Alert, AlertRule, AlertStatus
from app.alerts.service import evaluate_po_overdue
from app.auth.models import Organization
from app.auth.org_settings import effective_settings
from app.auth.schemas import OrgSettings
from app.core import clock, idempotency
from app.core.crud import check_version, field_error, get_owned, org_today, run_with_retry
from app.core.dbtypes import DataSource, m2, q4
from app.core.deps import PageParams, Principal, require_permission
from app.core.errors import AppError, not_found
from app.core.numbering import next_number
from app.core.permissions import Permission, UserRole
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import load_items
from app.inventory.views import item_ref
from app.platform.audit import record_audit
from app.procurement.models import (
    POStatus,
    POStatusHistory,
    PriceSource,
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
    SupplierDelivery,
    SupplierItem,
    SupplierPriceHistory,
)
from app.procurement.schemas import (
    ApprovalInfo,
    ExpectedDateIn,
    POCreate,
    POLineIn,
    POLineOut,
    POOut,
    POSummary,
    POUpdate,
    StatusHistoryOut,
    TransitionIn,
)
from app.procurement.suppliers import supplier_ref

router = APIRouter(prefix="/procurement/purchase-orders", tags=["Procurement: purchase orders"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
P = POStatus
OPEN_FOR_RECEIPT = (P.ORDERED, P.PARTIALLY_RECEIVED)


# ── Helpers ──────────────────────────────────────────────────────────────────


async def po_lines(
    db: AsyncSession, org_id: uuid.UUID, po_ids: list[uuid.UUID], *, for_update: bool = False
) -> dict[uuid.UUID, list[PurchaseOrderLine]]:
    out: dict[uuid.UUID, list[PurchaseOrderLine]] = defaultdict(list)
    if not po_ids:
        return out
    stmt = (
        select(PurchaseOrderLine)
        .where(PurchaseOrderLine.org_id == org_id, PurchaseOrderLine.po_id.in_(po_ids))
        .order_by(PurchaseOrderLine.po_id, PurchaseOrderLine.line_no)
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    for line in (await db.execute(stmt)).scalars():
        out[line.po_id].append(line)
    return out


def open_qty(line: PurchaseOrderLine) -> Decimal:
    return q4(max(Decimal(0), line.qty_ordered - line.qty_accepted - line.qty_cancelled))


async def org_settings(db: AsyncSession, org_id: uuid.UUID) -> OrgSettings:
    org = await db.get(Organization, org_id)
    assert org is not None
    return effective_settings(org)


def _invalid(po: PurchaseOrder, action: str) -> AppError:
    return AppError(
        409,
        "INVALID_TRANSITION",
        f"{po.po_number} is {po.status.value.replace('_', ' ')}; it can't be {action}.",
        {"status": po.status.value, "action": action},
    )


def allowed_actions(
    po: PurchaseOrder,
    lines: list[PurchaseOrderLine],
    principal: Principal | None,
    settings: OrgSettings,
) -> list[str]:
    if principal is None:
        return []
    has = principal.has
    actions: list[str] = []
    if po.status == P.DRAFT:
        if has(Permission.PO_CREATE):
            actions.append("edit")
        if has(Permission.PO_SUBMIT):
            actions.append("submit")
    if po.status == P.PENDING_APPROVAL and has(Permission.PO_APPROVE):
        high_value_ok = po.total_amount <= settings.po_approval_threshold_inr or has(
            Permission.PO_APPROVE_HIGH_VALUE
        )
        self_ok = po.created_by != principal.user_id or (
            settings.allow_self_approval and principal.role == UserRole.ADMIN
        )
        if high_value_ok and self_ok:
            actions += ["approve", "reject"]
    if po.status == P.APPROVED and has(Permission.PO_ORDER):
        actions.append("mark_ordered")
    if po.status in (P.APPROVED, *OPEN_FOR_RECEIPT) and has(Permission.PO_ORDER):
        actions.append("revise_dates")
    if po.status in OPEN_FOR_RECEIPT and has(Permission.GRN_POST):
        actions.append("receive")
    nothing_received = all(ln.qty_received == 0 for ln in lines)
    if has(Permission.PO_CANCEL):
        if po.status in (P.DRAFT, P.PENDING_APPROVAL, P.APPROVED) or (
            po.status == P.ORDERED and nothing_received
        ):
            actions.append("cancel")
        if po.status == P.PARTIALLY_RECEIVED:
            actions.append("close_short")
    return actions


def is_overdue(po: PurchaseOrder, lines: list[PurchaseOrderLine], today: date) -> bool:
    return po.status in OPEN_FOR_RECEIPT and any(
        open_qty(ln) > 0 and ln.expected_date < today for ln in lines
    )


async def pos_out(
    db: AsyncSession,
    org_id: uuid.UUID,
    pos: list[PurchaseOrder],
    principal: Principal | None = None,
) -> list[POOut]:
    settings = await org_settings(db, org_id)
    today = await org_today(db, org_id)
    lines = await po_lines(db, org_id, [p.id for p in pos])
    items = await load_items(db, org_id, {ln.item_id for ls in lines.values() for ln in ls})
    suppliers = {
        s.id: s
        for s in (
            await db.execute(
                select(Supplier).where(
                    Supplier.org_id == org_id, Supplier.id.in_({p.supplier_id for p in pos})
                )
            )
        ).scalars()
    }
    threshold = settings.po_approval_threshold_inr
    out = []
    for po in pos:
        ls = lines.get(po.id, [])
        out.append(
            POOut(
                id=po.id,
                po_number=po.po_number,
                supplier=supplier_ref(suppliers[po.supplier_id]),
                requisition_id=po.requisition_id,
                status=po.status,
                order_date=po.order_date,
                expected_date=po.expected_date,
                total_amount=po.total_amount,
                notes=po.notes,
                created_by=po.created_by,
                submitted_at=po.submitted_at,
                ordered_by=po.ordered_by,
                ordered_at=po.ordered_at,
                cancelled_at=po.cancelled_at,
                cancel_reason=po.cancel_reason,
                short_closed=po.short_closed,
                is_overdue=is_overdue(po, ls, today),
                data_source=po.data_source,
                version=po.version,
                created_at=po.created_at,
                updated_at=po.updated_at,
                approval=ApprovalInfo(
                    threshold=threshold,
                    requires_high_value_approval=po.total_amount > threshold,
                    approved_by=po.approved_by,
                    approved_at=po.approved_at,
                    comment=po.approval_comment,
                ),
                lines=[
                    POLineOut(
                        id=ln.id,
                        line_no=ln.line_no,
                        item=item_ref(items[ln.item_id]),
                        qty_ordered=ln.qty_ordered,
                        qty_received=ln.qty_received,
                        qty_accepted=ln.qty_accepted,
                        qty_rejected=ln.qty_rejected,
                        qty_cancelled=ln.qty_cancelled,
                        qty_open=open_qty(ln),
                        unit_price=ln.unit_price,
                        line_amount=m2(ln.qty_ordered * ln.unit_price),
                        promised_date=ln.promised_date,
                        expected_date=ln.expected_date,
                    )
                    for ln in ls
                ],
                allowed_actions=allowed_actions(po, ls, principal, settings),
            )
        )
    return out


async def po_out(
    db: AsyncSession, org_id: uuid.UUID, po: PurchaseOrder, principal: Principal | None = None
) -> POOut:
    await db.flush()
    await db.refresh(po)
    return (await pos_out(db, org_id, [po], principal))[0]


async def record_status(
    db: AsyncSession,
    principal: Principal | None,
    po: PurchaseOrder,
    to: POStatus,
    comment: str | None = None,
    *,
    user_id: uuid.UUID | None = None,
) -> None:
    changed_by = user_id or (principal.user_id if principal else None)
    db.add(
        POStatusHistory(
            org_id=po.org_id,
            po_id=po.id,
            from_status=po.status,
            to_status=to,
            changed_by=changed_by,
            comment=comment,
            created_at=clock.now(),  # wall clock: several changes can share a transaction
        )
    )
    before = po.status
    po.status = to
    await record_audit(
        db,
        org_id=po.org_id,
        user_id=changed_by,
        action=f"purchase_order.{to.value}",
        entity_type="purchase_order",
        entity_id=po.id,
        before={"status": before.value},
        after={
            "po_number": po.po_number,
            "status": to.value,
            "total_amount": f"{po.total_amount:.2f}",
            "comment": comment,
        },
    )


async def build_lines(
    db: AsyncSession,
    org_id: uuid.UUID,
    supplier: Supplier,
    lines_in: list[POLineIn],
    default_expected: date,
) -> list[PurchaseOrderLine]:
    items = await load_items(db, org_id, [ln.item_id for ln in lines_in])
    catalogue = {
        si.item_id: si
        for si in (
            await db.execute(
                select(SupplierItem).where(
                    SupplierItem.org_id == org_id,
                    SupplierItem.supplier_id == supplier.id,
                    SupplierItem.item_id.in_([ln.item_id for ln in lines_in]),
                    SupplierItem.is_active.is_(True),
                )
            )
        ).scalars()
    }
    out = []
    for n, ln in enumerate(lines_in, start=1):
        info = items.get(ln.item_id)
        if info is None:
            raise field_error(["lines", n - 1, "item_id"], "Unknown item.", "NOT_FOUND")
        if not info.item.is_active:
            raise AppError(409, "ITEM_INACTIVE", f"{info.item.sku} is inactive.")
        price = ln.unit_price
        if price is None:
            if ln.item_id not in catalogue:
                raise field_error(
                    ["lines", n - 1, "unit_price"],
                    f"{supplier.code} has no catalogue price for {info.item.sku}. Enter the "
                    "agreed price, or add it to the supplier's catalogue.",
                    "PRICE_UNKNOWN",
                )
            price = catalogue[ln.item_id].unit_price
        out.append(
            PurchaseOrderLine(
                org_id=org_id,
                line_no=n,
                item_id=ln.item_id,
                qty_ordered=q4(ln.quantity),
                unit_price=q4(price),
                expected_date=ln.expected_date or default_expected,
            )
        )
    return out


def _total(lines: list[PurchaseOrderLine]) -> Decimal:
    return m2(sum((ln.qty_ordered * ln.unit_price for ln in lines), Decimal(0)))


async def create_po(
    db: AsyncSession,
    principal: Principal,
    supplier: Supplier,
    expected_date: date,
    lines_in: list[POLineIn],
    *,
    notes: str | None = None,
    requisition_id: uuid.UUID | None = None,
    data_source: DataSource = DataSource.MANUAL,
    on: date | None = None,
) -> PurchaseOrder:
    org_id = principal.org_id
    if not supplier.is_active:
        raise AppError(409, "SUPPLIER_INACTIVE", f"{supplier.code} is inactive.")
    lines = await build_lines(db, org_id, supplier, lines_in, expected_date)
    po = PurchaseOrder(
        org_id=org_id,
        po_number=await next_number(
            db, org_id, "purchase_order", on or await org_today(db, org_id)
        ),
        supplier_id=supplier.id,
        requisition_id=requisition_id,
        status=P.DRAFT,
        expected_date=expected_date,
        total_amount=_total(lines),
        notes=notes,
        created_by=principal.user_id,
        data_source=data_source,
    )
    db.add(po)
    await db.flush()
    for ln in lines:
        ln.po_id = po.id
        db.add(ln)
    db.add(
        POStatusHistory(
            org_id=org_id, po_id=po.id, from_status=None, to_status=P.DRAFT,
            changed_by=principal.user_id, comment="Created", created_at=clock.now(),
        )
    )  # fmt: skip
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="purchase_order.create",
        entity_type="purchase_order",
        entity_id=po.id,
        after={
            "po_number": po.po_number,
            "supplier": supplier.code,
            "total_amount": f"{po.total_amount:.2f}",
            "lines": len(lines),
        },
    )
    await db.flush()
    return po


async def _load(
    db: AsyncSession, principal: Principal, po_id: uuid.UUID, version: int | None = None
) -> PurchaseOrder:
    po = await get_owned(
        db, PurchaseOrder, principal.org_id, po_id, "Purchase order", for_update=True
    )
    if version is not None:
        check_version(po, version, "purchase order")
    return po


# ── Transitions (also used by the synthetic data generator) ──────────────────


async def submit(db: AsyncSession, principal: Principal, po: PurchaseOrder) -> None:
    if po.status != P.DRAFT:
        raise _invalid(po, "submitted")
    lines = (await po_lines(db, po.org_id, [po.id]))[po.id]
    if not lines:
        raise AppError(409, "EMPTY_ORDER", "Add at least one line before submitting.")
    supplier = await db.get(Supplier, po.supplier_id)
    if supplier is None or not supplier.is_active:
        raise AppError(409, "SUPPLIER_INACTIVE", "The supplier is inactive.")
    po.submitted_at = clock.now()
    await record_status(db, principal, po, P.PENDING_APPROVAL)
    po.version += 1


async def approve(
    db: AsyncSession, principal: Principal, po: PurchaseOrder, comment: str | None
) -> None:
    if po.status != P.PENDING_APPROVAL:
        raise _invalid(po, "approved")
    if not principal.has(Permission.PO_APPROVE):
        raise AppError(
            403, "INSUFFICIENT_PERMISSIONS", "You can't approve purchase orders.",
            {"required": [Permission.PO_APPROVE.value]},
        )  # fmt: skip
    settings = await org_settings(db, po.org_id)
    threshold = settings.po_approval_threshold_inr
    if po.total_amount > threshold and not principal.has(Permission.PO_APPROVE_HIGH_VALUE):
        raise AppError(
            403,
            "APPROVAL_LIMIT_EXCEEDED",
            f"{po.po_number} totals ₹{po.total_amount:,.2f}, above the ₹{threshold:,.2f} "
            "approval limit: it needs a business owner or admin.",
            {"total_amount": f"{po.total_amount:.2f}", "threshold": f"{threshold:.2f}"},
        )
    if po.created_by == principal.user_id:
        allowed = settings.allow_self_approval and principal.role == UserRole.ADMIN
        if not allowed or not (comment or "").strip():
            raise AppError(
                403,
                "SELF_APPROVAL_FORBIDDEN",
                "You created this purchase order, so someone else must approve it."
                if not allowed
                else "Self-approval is allowed here, but it needs a comment explaining why.",
            )
    po.approved_by = principal.user_id
    po.approved_at = clock.now()
    po.approval_comment = comment
    await record_status(db, principal, po, P.APPROVED, comment)
    po.version += 1


async def reject(db: AsyncSession, principal: Principal, po: PurchaseOrder, comment: str) -> None:
    if po.status != P.PENDING_APPROVAL:
        raise _invalid(po, "rejected")
    if po.created_by == principal.user_id and not (
        (await org_settings(db, po.org_id)).allow_self_approval and principal.role == UserRole.ADMIN
    ):
        raise AppError(
            403, "SELF_APPROVAL_FORBIDDEN", "Withdraw your own PO by cancelling it instead."
        )
    po.submitted_at = None
    await record_status(db, principal, po, P.DRAFT, f"Rejected: {comment}")
    po.version += 1


async def mark_ordered(
    db: AsyncSession,
    principal: Principal,
    po: PurchaseOrder,
    *,
    order_date: date | None = None,
    comment: str | None = None,
    as_of: date | None = None,
) -> None:
    """`as_of` replays history (synthetic data): alerts are evaluated as of that date."""
    if po.status != P.APPROVED:
        raise _invalid(po, "marked as ordered")
    today = await _as_of(db, po.org_id, as_of)
    order_date = order_date or today
    if order_date > today:
        raise field_error(["order_date"], "The order date can't be in the future.")
    lines = (await po_lines(db, po.org_id, [po.id], for_update=True))[po.id]
    for ln in lines:
        ln.promised_date = ln.expected_date  # frozen: reliability is measured against it
        db.add(
            SupplierPriceHistory(
                org_id=po.org_id,
                supplier_id=po.supplier_id,
                item_id=ln.item_id,
                unit_price=ln.unit_price,
                effective_date=order_date,
                source=PriceSource.PURCHASE_ORDER,
                source_id=po.id,
            )
        )
        db.add(
            SupplierDelivery(
                org_id=po.org_id,
                supplier_id=po.supplier_id,
                po_line_id=ln.id,
                item_id=ln.item_id,
                promised_date=ln.expected_date,
                qty_ordered=ln.qty_ordered,
            )
        )
    po.order_date = order_date
    po.ordered_by = principal.user_id
    po.ordered_at = clock.now()
    await record_status(
        db, principal, po, P.ORDERED, comment or "Sent to the supplier outside StockMind"
    )
    po.version += 1
    await db.flush()
    await evaluate_po_overdue(db, po.org_id, today, [po.id])


async def _as_of(db: AsyncSession, org_id: uuid.UUID, as_of: date | None) -> date:
    today = await org_today(db, org_id)
    if as_of is not None and as_of > today:
        raise field_error(["as_of"], "Can't act on a future date.")
    return as_of or today


async def _close_deliveries(
    db: AsyncSession, po: PurchaseOrder, lines: list[PurchaseOrderLine], on: date | None
) -> None:
    rows = (
        await db.execute(
            select(SupplierDelivery)
            .where(
                SupplierDelivery.org_id == po.org_id,
                SupplierDelivery.po_line_id.in_([ln.id for ln in lines]),
            )
            .with_for_update()
        )
    ).scalars()
    for d in rows:
        if not d.closed:
            d.closed = True
            d.completed_date = d.completed_date or on


async def cancel(
    db: AsyncSession,
    principal: Principal,
    po: PurchaseOrder,
    reason: str,
    *,
    as_of: date | None = None,
) -> None:
    lines = (await po_lines(db, po.org_id, [po.id], for_update=True))[po.id]
    if po.status == P.ORDERED and any(ln.qty_received > 0 for ln in lines):
        raise AppError(
            409, "ALREADY_RECEIVED", "Goods have been received; close the PO short instead."
        )
    if po.status not in (P.DRAFT, P.PENDING_APPROVAL, P.APPROVED, P.ORDERED):
        raise _invalid(po, "cancelled")
    was_ordered = po.status == P.ORDERED
    for ln in lines:
        ln.qty_cancelled = q4(ln.qty_ordered - ln.qty_accepted)
    if was_ordered:
        await _close_deliveries(db, po, lines, None)
    po.cancelled_at = clock.now()
    po.cancel_reason = reason
    await record_status(db, principal, po, P.CANCELLED, reason)
    po.version += 1
    await db.flush()
    await evaluate_po_overdue(db, po.org_id, await _as_of(db, po.org_id, as_of), [po.id])


async def close_short(
    db: AsyncSession,
    principal: Principal,
    po: PurchaseOrder,
    reason: str,
    *,
    as_of: date | None = None,
) -> None:
    if po.status != P.PARTIALLY_RECEIVED:
        raise _invalid(po, "closed short")
    today = await _as_of(db, po.org_id, as_of)
    lines = (await po_lines(db, po.org_id, [po.id], for_update=True))[po.id]
    for ln in lines:
        ln.qty_cancelled = q4(ln.qty_cancelled + open_qty(ln))
    await _close_deliveries(db, po, lines, today)
    po.short_closed = True
    await record_status(db, principal, po, P.RECEIVED, f"Closed short: {reason}")
    po.version += 1
    await db.flush()
    await evaluate_po_overdue(db, po.org_id, today, [po.id])


async def revise_expected_date(
    db: AsyncSession,
    principal: Principal,
    po: PurchaseOrder,
    line_id: uuid.UUID,
    expected_date: date,
    comment: str | None = None,
    *,
    as_of: date | None = None,
) -> None:
    """Move a line's expected date; its promised date (what reliability is measured
    against) stays as ordered."""
    if po.status not in (P.APPROVED, *OPEN_FOR_RECEIPT):
        raise _invalid(po, "re-dated")
    lines = (await po_lines(db, po.org_id, [po.id], for_update=True))[po.id]
    line = next((ln for ln in lines if ln.id == line_id), None)
    if line is None:
        raise not_found("Purchase order line")
    before = line.expected_date
    line.expected_date = expected_date
    po.version += 1
    await record_audit(
        db,
        org_id=po.org_id,
        user_id=principal.user_id,
        action="purchase_order.expected_date",
        entity_type="purchase_order",
        entity_id=po.id,
        before={"line_no": line.line_no, "expected_date": before.isoformat()},
        after={
            "line_no": line.line_no,
            "expected_date": expected_date.isoformat(),
            "comment": comment,
        },
    )
    await db.flush()
    await evaluate_po_overdue(db, po.org_id, await _as_of(db, po.org_id, as_of), [po.id])


def _require(principal: Principal, perm: Permission) -> None:
    if not principal.has(perm):
        raise AppError(
            403,
            "INSUFFICIENT_PERMISSIONS",
            "You do not have permission to perform this action.",
            {"required": [perm.value]},
        )


def _comment_required(data: TransitionIn, what: str) -> str:
    comment = (data.comment or "").strip()
    if not comment:
        raise field_error(["comment"], f"Say why the purchase order is being {what}.")
    return comment


# ── Endpoints ────────────────────────────────────────────────────────────────

_read = require_permission(Permission.PO_READ)


@router.get("", response_model=Page[POSummary], responses=_ERRORS, summary="List purchase orders")
async def list_pos(
    page: PageParams = Depends(),
    status_filter: list[POStatus] | None = Query(None, alias="status"),
    supplier_id: uuid.UUID | None = None,
    item_id: uuid.UUID | None = None,
    q: str | None = Query(None, max_length=64, description="PO number"),
    overdue: bool | None = Query(None, description="Only POs with an open PO_OVERDUE alert"),
    created_from: date | None = None,
    created_to: date | None = None,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[POSummary]:
    org_id = principal.org_id
    conditions: list[Any] = [PurchaseOrder.org_id == org_id]
    if status_filter:
        conditions.append(PurchaseOrder.status.in_(status_filter))
    if supplier_id:
        conditions.append(PurchaseOrder.supplier_id == supplier_id)
    if item_id:
        conditions.append(
            exists().where(
                PurchaseOrderLine.org_id == org_id,
                PurchaseOrderLine.po_id == PurchaseOrder.id,
                PurchaseOrderLine.item_id == item_id,
            )
        )
    if q:
        conditions.append(PurchaseOrder.po_number.ilike(f"%{q.strip()}%"))
    if created_from:
        conditions.append(func.date(PurchaseOrder.created_at) >= created_from)
    if created_to:
        conditions.append(func.date(PurchaseOrder.created_at) <= created_to)
    if overdue is not None:
        has_alert = exists().where(
            Alert.org_id == org_id,
            Alert.rule == AlertRule.PO_OVERDUE,
            Alert.ref_id == PurchaseOrder.id,
            Alert.status != AlertStatus.RESOLVED,
        )
        conditions.append(has_alert if overdue else ~has_alert)
    total = (
        await db.execute(select(func.count()).select_from(PurchaseOrder).where(*conditions))
    ).scalar_one()
    pos = list(
        (
            await db.execute(
                select(PurchaseOrder)
                .where(*conditions)
                .order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.po_number.desc())
                .offset(page.offset)
                .limit(page.page_size)
            )
        ).scalars()
    )
    lines = await po_lines(db, org_id, [p.id for p in pos])
    suppliers = {
        s.id: s
        for s in (
            await db.execute(
                select(Supplier).where(
                    Supplier.org_id == org_id, Supplier.id.in_({p.supplier_id for p in pos})
                )
            )
        ).scalars()
    }
    today = await org_today(db, org_id)
    return Page.build(
        [
            POSummary(
                id=p.id,
                po_number=p.po_number,
                supplier=supplier_ref(suppliers[p.supplier_id]),
                status=p.status,
                order_date=p.order_date,
                expected_date=p.expected_date,
                total_amount=p.total_amount,
                line_count=len(lines.get(p.id, [])),
                is_overdue=is_overdue(p, lines.get(p.id, []), today),
                data_source=p.data_source,
                created_at=p.created_at,
                updated_at=p.updated_at,
            )
            for p in pos
        ],
        total,
        page,
    )


@router.post(
    "",
    response_model=POOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a draft purchase order (requires Idempotency-Key)",
)
async def create_purchase_order(
    data: POCreate,
    request: Request,
    principal: Principal = Depends(require_permission(Permission.PO_CREATE)),
    db: AsyncSession = Depends(get_db),
) -> Any:
    org_id = principal.org_id

    async def work() -> Any:
        claim = await idempotency.claim(
            db,
            request,
            org_id=org_id,
            user_id=principal.user_id,
            body=data.model_dump(mode="json"),
            required=True,
        )
        if claim and claim.replay:
            return claim.replay
        supplier = await get_owned(db, Supplier, org_id, data.supplier_id, "Supplier")
        po = await create_po(
            db, principal, supplier, data.expected_date, data.lines, notes=data.notes
        )
        body = (await po_out(db, org_id, po, principal)).model_dump(mode="json")
        await idempotency.store_response(
            db, claim, org_id=org_id, user_id=principal.user_id, status_code=201, body=body
        )
        await db.commit()
        return JSONResponse(body, status_code=201)

    return await run_with_retry(db, work)


@router.get("/{po_id}", response_model=POOut, responses=_ERRORS, summary="One purchase order")
async def get_purchase_order(
    po_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> POOut:
    po = await get_owned(db, PurchaseOrder, principal.org_id, po_id, "Purchase order")
    return (await pos_out(db, principal.org_id, [po], principal))[0]


@router.patch(
    "/{po_id}", response_model=POOut, responses=_ERRORS, summary="Edit a draft purchase order"
)
async def update_purchase_order(
    po_id: uuid.UUID,
    data: POUpdate,
    principal: Principal = Depends(require_permission(Permission.PO_CREATE)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    org_id = principal.org_id
    po = await _load(db, principal, po_id, data.version)
    if po.status != P.DRAFT:
        raise _invalid(po, "edited")
    supplier = await get_owned(db, Supplier, org_id, po.supplier_id, "Supplier")
    if data.expected_date:
        po.expected_date = data.expected_date
    if "notes" in data.model_fields_set:
        po.notes = data.notes
    if data.lines is not None:
        for ln in (await po_lines(db, org_id, [po.id], for_update=True))[po.id]:
            await db.delete(ln)
        await db.flush()
        new_lines = await build_lines(db, org_id, supplier, data.lines, po.expected_date)
        for ln in new_lines:
            ln.po_id = po.id
            db.add(ln)
        po.total_amount = _total(new_lines)
    po.version += 1
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="purchase_order.update",
        entity_type="purchase_order",
        entity_id=po.id,
        after={"total_amount": f"{po.total_amount:.2f}", "lines_replaced": data.lines is not None},
    )
    out = await po_out(db, org_id, po, principal)
    await db.commit()
    return out


async def _transition(
    db: AsyncSession,
    principal: Principal,
    po_id: uuid.UUID,
    data: TransitionIn,
    perm: Permission,
    action: Any,
) -> POOut:
    _require(principal, perm)

    async def work() -> POOut:
        po = await _load(db, principal, po_id, data.version)
        await action(po)
        out = await po_out(db, principal.org_id, po, principal)
        await db.commit()
        return out

    return await run_with_retry(db, work)


@router.post("/{po_id}/submit", response_model=POOut, responses=_ERRORS, summary="Submit")
async def submit_po(
    po_id: uuid.UUID,
    data: TransitionIn,
    principal: Principal = Depends(require_permission(Permission.PO_SUBMIT)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    return await _transition(
        db, principal, po_id, data, Permission.PO_SUBMIT, lambda po: submit(db, principal, po)
    )


@router.post("/{po_id}/approve", response_model=POOut, responses=_ERRORS, summary="Approve")
async def approve_po(
    po_id: uuid.UUID,
    data: TransitionIn,
    principal: Principal = Depends(require_permission(Permission.PO_APPROVE)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    return await _transition(
        db,
        principal,
        po_id,
        data,
        Permission.PO_APPROVE,
        lambda po: approve(db, principal, po, data.comment),
    )


@router.post(
    "/{po_id}/reject",
    response_model=POOut,
    responses=_ERRORS,
    summary="Send back to draft (comment required)",
)
async def reject_po(
    po_id: uuid.UUID,
    data: TransitionIn,
    principal: Principal = Depends(require_permission(Permission.PO_APPROVE)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    comment = _comment_required(data, "rejected")
    return await _transition(
        db,
        principal,
        po_id,
        data,
        Permission.PO_APPROVE,
        lambda po: reject(db, principal, po, comment),
    )


@router.post(
    "/{po_id}/mark-ordered",
    response_model=POOut,
    responses=_ERRORS,
    summary="Record that the PO was sent to the supplier (StockMind never sends it)",
)
async def mark_po_ordered(
    po_id: uuid.UUID,
    data: TransitionIn,
    principal: Principal = Depends(require_permission(Permission.PO_ORDER)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    return await _transition(
        db,
        principal,
        po_id,
        data,
        Permission.PO_ORDER,
        lambda po: mark_ordered(db, principal, po, comment=data.comment),
    )


@router.post(
    "/{po_id}/cancel", response_model=POOut, responses=_ERRORS, summary="Cancel (reason required)"
)
async def cancel_po(
    po_id: uuid.UUID,
    data: TransitionIn,
    principal: Principal = Depends(require_permission(Permission.PO_CANCEL)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    reason = _comment_required(data, "cancelled")
    return await _transition(
        db,
        principal,
        po_id,
        data,
        Permission.PO_CANCEL,
        lambda po: cancel(db, principal, po, reason),
    )


@router.post(
    "/{po_id}/close-short",
    response_model=POOut,
    responses=_ERRORS,
    summary="Accept a partial delivery as final (reason required)",
)
async def close_po_short(
    po_id: uuid.UUID,
    data: TransitionIn,
    principal: Principal = Depends(require_permission(Permission.PO_CANCEL)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    reason = _comment_required(data, "closed short")
    return await _transition(
        db,
        principal,
        po_id,
        data,
        Permission.PO_CANCEL,
        lambda po: close_short(db, principal, po, reason),
    )


@router.patch(
    "/{po_id}/lines/{line_id}/expected-date",
    response_model=POOut,
    responses=_ERRORS,
    summary="Revise a line's expected date (the promised date stays as ordered)",
)
async def revise_expected_date_endpoint(
    po_id: uuid.UUID,
    line_id: uuid.UUID,
    data: ExpectedDateIn,
    principal: Principal = Depends(require_permission(Permission.PO_ORDER)),
    db: AsyncSession = Depends(get_db),
) -> POOut:
    po = await _load(db, principal, po_id, data.version)
    await revise_expected_date(db, principal, po, line_id, data.expected_date, data.comment)
    out = await po_out(db, principal.org_id, po, principal)
    await db.commit()
    return out


@router.get(
    "/{po_id}/history",
    response_model=list[StatusHistoryOut],
    responses=_ERRORS,
    summary="Status history",
)
async def po_history(
    po_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> list[StatusHistoryOut]:
    await get_owned(db, PurchaseOrder, principal.org_id, po_id, "Purchase order")
    rows = (
        await db.execute(
            select(POStatusHistory)
            .where(POStatusHistory.org_id == principal.org_id, POStatusHistory.po_id == po_id)
            .order_by(POStatusHistory.created_at, POStatusHistory.id)
        )
    ).scalars()
    return [
        StatusHistoryOut(
            from_status=h.from_status,
            to_status=h.to_status,
            changed_by=h.changed_by,
            comment=h.comment,
            created_at=h.created_at,
        )
        for h in rows
    ]
