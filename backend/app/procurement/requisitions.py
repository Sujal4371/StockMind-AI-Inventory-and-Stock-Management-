"""Purchase requisitions: a request to buy, approved by someone other than the requester,
then converted into one draft purchase order per supplier."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.crud import check_version, field_error, get_owned, org_today, run_with_retry
from app.core.deps import PageParams, Principal, require_permission
from app.core.errors import AppError
from app.core.numbering import next_number
from app.core.permissions import Permission, UserRole
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import load_items
from app.inventory.views import item_ref
from app.platform.audit import record_audit
from app.procurement.models import (
    PurchaseRequisition,
    PurchaseRequisitionLine,
    RequisitionStatus,
    Supplier,
    SupplierItem,
)
from app.procurement.purchase_orders import create_po, org_settings, pos_out
from app.procurement.schemas import (
    ConvertIn,
    DecisionIn,
    POLineIn,
    RequisitionCreate,
    RequisitionLineIn,
    RequisitionLineOut,
    RequisitionOut,
    RequisitionUpdate,
)
from app.procurement.suppliers import supplier_ref

router = APIRouter(prefix="/procurement/requisitions", tags=["Procurement: requisitions"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
R = RequisitionStatus
_read = require_permission(Permission.PO_READ)
_create = require_permission(Permission.REQUISITION_CREATE)
_approve = require_permission(Permission.REQUISITION_APPROVE)


def _actions(pr: PurchaseRequisition, principal: Principal, self_ok: bool) -> list[str]:
    has = principal.has
    mine = pr.requested_by == principal.user_id
    actions: list[str] = []
    if (
        pr.status == R.DRAFT
        and (mine or principal.role == UserRole.ADMIN)
        and has(Permission.REQUISITION_CREATE)
    ):
        actions += ["edit", "submit"]
    if pr.status == R.SUBMITTED and has(Permission.REQUISITION_APPROVE) and (not mine or self_ok):
        actions += ["approve", "reject"]
    if pr.status == R.APPROVED and has(Permission.PO_CREATE):
        actions.append("convert")
    if pr.status in (R.DRAFT, R.SUBMITTED, R.APPROVED) and (
        mine or has(Permission.REQUISITION_APPROVE)
    ):
        actions.append("cancel")
    return actions


async def requisitions_out(
    db: AsyncSession, principal: Principal, prs: list[PurchaseRequisition]
) -> list[RequisitionOut]:
    org_id = principal.org_id
    if not prs:
        return []
    lines: dict[uuid.UUID, list[PurchaseRequisitionLine]] = defaultdict(list)
    for ln in (
        await db.execute(
            select(PurchaseRequisitionLine)
            .where(
                PurchaseRequisitionLine.org_id == org_id,
                PurchaseRequisitionLine.requisition_id.in_([p.id for p in prs]),
            )
            .order_by(PurchaseRequisitionLine.requisition_id, PurchaseRequisitionLine.line_no)
        )
    ).scalars():
        lines[ln.requisition_id].append(ln)
    all_lines = [ln for ls in lines.values() for ln in ls]
    items = await load_items(db, org_id, {ln.item_id for ln in all_lines})
    sup_ids = {ln.suggested_supplier_id for ln in all_lines if ln.suggested_supplier_id}
    suppliers = {
        s.id: s
        for s in (
            await db.execute(
                select(Supplier).where(Supplier.org_id == org_id, Supplier.id.in_(sup_ids))
            )
        ).scalars()
    }
    settings = await org_settings(db, org_id)
    self_ok = settings.allow_self_approval and principal.role == UserRole.ADMIN
    return [
        RequisitionOut(
            id=pr.id,
            number=pr.number,
            source=pr.source,
            source_ref=pr.source_ref,
            status=pr.status,
            needed_by=pr.needed_by,
            notes=pr.notes,
            requested_by=pr.requested_by,
            submitted_at=pr.submitted_at,
            decided_by=pr.decided_by,
            decided_at=pr.decided_at,
            decision_comment=pr.decision_comment,
            version=pr.version,
            created_at=pr.created_at,
            updated_at=pr.updated_at,
            lines=[
                RequisitionLineOut(
                    id=ln.id,
                    line_no=ln.line_no,
                    item=item_ref(items[ln.item_id]),
                    quantity=ln.quantity,
                    suggested_supplier=(
                        supplier_ref(suppliers[ln.suggested_supplier_id])
                        if ln.suggested_supplier_id
                        else None
                    ),
                    suggested_unit_price=ln.suggested_unit_price,
                    po_id=ln.po_id,
                    notes=ln.notes,
                )
                for ln in lines.get(pr.id, [])
            ],
            po_ids=sorted({ln.po_id for ln in lines.get(pr.id, []) if ln.po_id}, key=str),
            allowed_actions=_actions(pr, principal, self_ok),
        )
        for pr in prs
    ]


async def _one(db: AsyncSession, principal: Principal, pr: PurchaseRequisition) -> RequisitionOut:
    await db.flush()
    await db.refresh(pr)
    return (await requisitions_out(db, principal, [pr]))[0]


async def _add_lines(
    db: AsyncSession, org_id: uuid.UUID, pr: PurchaseRequisition, lines_in: list[RequisitionLineIn]
) -> None:
    items = await load_items(db, org_id, [ln.item_id for ln in lines_in])
    sup_ids = {ln.suggested_supplier_id for ln in lines_in if ln.suggested_supplier_id}
    known = set(
        (
            await db.execute(
                select(Supplier.id).where(Supplier.org_id == org_id, Supplier.id.in_(sup_ids))
            )
        ).scalars()
    )
    for n, ln in enumerate(lines_in, start=1):
        if ln.item_id not in items:
            raise field_error(["lines", n - 1, "item_id"], "Unknown item.", "NOT_FOUND")
        if ln.suggested_supplier_id and ln.suggested_supplier_id not in known:
            raise field_error(
                ["lines", n - 1, "suggested_supplier_id"], "Unknown supplier.", "NOT_FOUND"
            )
        db.add(
            PurchaseRequisitionLine(
                org_id=org_id,
                requisition_id=pr.id,
                line_no=n,
                item_id=ln.item_id,
                quantity=ln.quantity,
                suggested_supplier_id=ln.suggested_supplier_id,
                suggested_unit_price=ln.suggested_unit_price,
                notes=ln.notes,
            )
        )
    await db.flush()


async def _audit(db: AsyncSession, principal: Principal, pr: PurchaseRequisition, action: str,
                 **after: Any) -> None:  # fmt: skip
    await record_audit(
        db,
        org_id=pr.org_id,
        user_id=principal.user_id,
        action=f"requisition.{action}",
        entity_type="requisition",
        entity_id=pr.id,
        after={"number": pr.number, "status": pr.status.value, **after},
    )


@router.get("", response_model=Page[RequisitionOut], responses=_ERRORS, summary="Requisitions")
async def list_requisitions(
    page: PageParams = Depends(),
    status_filter: list[RequisitionStatus] | None = Query(None, alias="status"),
    mine: bool = False,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[RequisitionOut]:
    conditions: list[Any] = [PurchaseRequisition.org_id == principal.org_id]
    if status_filter:
        conditions.append(PurchaseRequisition.status.in_(status_filter))
    if mine:
        conditions.append(PurchaseRequisition.requested_by == principal.user_id)
    total = (
        await db.execute(select(func.count()).select_from(PurchaseRequisition).where(*conditions))
    ).scalar_one()
    prs = list(
        (
            await db.execute(
                select(PurchaseRequisition)
                .where(*conditions)
                .order_by(PurchaseRequisition.created_at.desc(), PurchaseRequisition.number.desc())
                .offset(page.offset)
                .limit(page.page_size)
            )
        ).scalars()
    )
    return Page.build(await requisitions_out(db, principal, prs), total, page)


@router.post(
    "",
    response_model=RequisitionOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a draft requisition",
)
async def create_requisition(
    data: RequisitionCreate,
    principal: Principal = Depends(_create),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    org_id = principal.org_id
    pr = PurchaseRequisition(
        org_id=org_id,
        number=await next_number(db, org_id, "requisition", await org_today(db, org_id)),
        source=data.source,
        source_ref=data.source_ref,
        needed_by=data.needed_by,
        notes=data.notes,
        requested_by=principal.user_id,
    )
    db.add(pr)
    await db.flush()
    await _add_lines(db, org_id, pr, data.lines)
    await _audit(db, principal, pr, "create", lines=len(data.lines))
    out = await _one(db, principal, pr)
    await db.commit()
    return out


@router.get(
    "/{requisition_id}", response_model=RequisitionOut, responses=_ERRORS, summary="Requisition"
)
async def get_requisition(
    requisition_id: uuid.UUID,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    pr = await get_owned(db, PurchaseRequisition, principal.org_id, requisition_id, "Requisition")
    return (await requisitions_out(db, principal, [pr]))[0]


async def _load(
    db: AsyncSession, principal: Principal, requisition_id: uuid.UUID, version: int
) -> PurchaseRequisition:
    pr = await get_owned(
        db, PurchaseRequisition, principal.org_id, requisition_id, "Requisition", for_update=True
    )
    check_version(pr, version, "requisition")
    return pr


def _invalid(pr: PurchaseRequisition, action: str) -> AppError:
    return AppError(
        409,
        "INVALID_TRANSITION",
        f"{pr.number} is {pr.status.value}; it can't be {action}.",
        {"status": pr.status.value, "action": action},
    )


def _own(pr: PurchaseRequisition, principal: Principal) -> None:
    if pr.requested_by != principal.user_id:
        raise AppError(403, "NOT_REQUESTER", "Only the requester can change or submit this.")


@router.patch(
    "/{requisition_id}", response_model=RequisitionOut, responses=_ERRORS, summary="Edit a draft"
)
async def update_requisition(
    requisition_id: uuid.UUID,
    data: RequisitionUpdate,
    principal: Principal = Depends(_create),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    pr = await _load(db, principal, requisition_id, data.version)
    _own(pr, principal)
    if pr.status != R.DRAFT:
        raise _invalid(pr, "edited")
    if "needed_by" in data.model_fields_set:
        pr.needed_by = data.needed_by
    if "notes" in data.model_fields_set:
        pr.notes = data.notes
    if data.lines is not None:
        for ln in (
            await db.execute(
                select(PurchaseRequisitionLine).where(
                    PurchaseRequisitionLine.org_id == pr.org_id,
                    PurchaseRequisitionLine.requisition_id == pr.id,
                )
            )
        ).scalars():
            await db.delete(ln)
        await db.flush()
        await _add_lines(db, pr.org_id, pr, data.lines)
    pr.version += 1
    await _audit(db, principal, pr, "update")
    out = await _one(db, principal, pr)
    await db.commit()
    return out


@router.post(
    "/{requisition_id}/submit", response_model=RequisitionOut, responses=_ERRORS, summary="Submit"
)
async def submit_requisition(
    requisition_id: uuid.UUID,
    data: DecisionIn,
    principal: Principal = Depends(_create),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    pr = await _load(db, principal, requisition_id, data.version)
    _own(pr, principal)
    if pr.status != R.DRAFT:
        raise _invalid(pr, "submitted")
    pr.status = R.SUBMITTED
    pr.submitted_at = clock.now()
    pr.version += 1
    await _audit(db, principal, pr, "submit")
    out = await _one(db, principal, pr)
    await db.commit()
    return out


async def _decide(
    db: AsyncSession, principal: Principal, pr: PurchaseRequisition, to: RequisitionStatus,
    comment: str | None,
) -> None:  # fmt: skip
    if pr.status != R.SUBMITTED:
        raise _invalid(pr, "approved" if to == R.APPROVED else "rejected")
    if pr.requested_by == principal.user_id:
        settings = await org_settings(db, pr.org_id)
        if not (settings.allow_self_approval and principal.role == UserRole.ADMIN and comment):
            raise AppError(
                403,
                "SELF_APPROVAL_FORBIDDEN",
                "You raised this requisition, so someone else must decide on it.",
            )
    pr.status = to
    pr.decided_by = principal.user_id
    pr.decided_at = clock.now()
    pr.decision_comment = comment
    pr.version += 1
    await _audit(db, principal, pr, to.value, comment=comment)


@router.post(
    "/{requisition_id}/approve", response_model=RequisitionOut, responses=_ERRORS, summary="Approve"
)
async def approve_requisition(
    requisition_id: uuid.UUID,
    data: DecisionIn,
    principal: Principal = Depends(_approve),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    pr = await _load(db, principal, requisition_id, data.version)
    await _decide(db, principal, pr, R.APPROVED, data.comment)
    out = await _one(db, principal, pr)
    await db.commit()
    return out


@router.post(
    "/{requisition_id}/reject",
    response_model=RequisitionOut,
    responses=_ERRORS,
    summary="Reject (comment required)",
)
async def reject_requisition(
    requisition_id: uuid.UUID,
    data: DecisionIn,
    principal: Principal = Depends(_approve),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    if not (data.comment or "").strip():
        raise field_error(["comment"], "Say why the requisition is rejected.")
    pr = await _load(db, principal, requisition_id, data.version)
    await _decide(db, principal, pr, R.REJECTED, data.comment)
    out = await _one(db, principal, pr)
    await db.commit()
    return out


@router.post(
    "/{requisition_id}/cancel", response_model=RequisitionOut, responses=_ERRORS, summary="Cancel"
)
async def cancel_requisition(
    requisition_id: uuid.UUID,
    data: DecisionIn,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> RequisitionOut:
    pr = await _load(db, principal, requisition_id, data.version)
    if pr.requested_by != principal.user_id and not principal.has(Permission.REQUISITION_APPROVE):
        raise AppError(
            403,
            "INSUFFICIENT_PERMISSIONS",
            "Only the requester or an approver can cancel a requisition.",
            {"required": [Permission.REQUISITION_APPROVE.value]},
        )
    if pr.status not in (R.DRAFT, R.SUBMITTED, R.APPROVED):
        raise _invalid(pr, "cancelled")
    pr.status = R.CANCELLED
    pr.decision_comment = data.comment or pr.decision_comment
    pr.version += 1
    await _audit(db, principal, pr, "cancel", comment=data.comment)
    out = await _one(db, principal, pr)
    await db.commit()
    return out


@router.post(
    "/{requisition_id}/convert",
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create one draft purchase order per supplier from an approved requisition",
)
async def convert_requisition(
    requisition_id: uuid.UUID,
    data: ConvertIn,
    principal: Principal = Depends(require_permission(Permission.PO_CREATE)),
    db: AsyncSession = Depends(get_db),
) -> Any:
    org_id = principal.org_id

    async def work() -> Any:
        pr = await _load(db, principal, requisition_id, data.version)
        if pr.status != R.APPROVED:
            raise _invalid(pr, "converted")
        lines = list(
            (
                await db.execute(
                    select(PurchaseRequisitionLine)
                    .where(
                        PurchaseRequisitionLine.org_id == org_id,
                        PurchaseRequisitionLine.requisition_id == pr.id,
                    )
                    .order_by(PurchaseRequisitionLine.line_no)
                    .with_for_update()
                )
            ).scalars()
        )
        unknown = set(data.supplier_overrides) - {ln.id for ln in lines}
        if unknown:
            raise field_error(["supplier_overrides"], "Unknown requisition line id(s).")
        preferred = {
            si.item_id: si.supplier_id
            for si in (
                await db.execute(
                    select(SupplierItem).where(
                        SupplierItem.org_id == org_id,
                        SupplierItem.item_id.in_([ln.item_id for ln in lines]),
                        SupplierItem.is_preferred.is_(True),
                        SupplierItem.is_active.is_(True),
                    )
                )
            ).scalars()
        }
        groups: dict[uuid.UUID, list[PurchaseRequisitionLine]] = defaultdict(list)
        items = await load_items(db, org_id, [ln.item_id for ln in lines])
        for ln in lines:
            supplier_id = (
                data.supplier_overrides.get(ln.id)
                or ln.suggested_supplier_id
                or preferred.get(ln.item_id)
            )
            if supplier_id is None:
                raise AppError(
                    400,
                    "SUPPLIER_REQUIRED",
                    f"Line {ln.line_no} ({items[ln.item_id].item.sku}) has no supplier: pick one "
                    "or mark a preferred supplier for the item.",
                    {"line_id": str(ln.id), "line_no": ln.line_no},
                )
            groups[supplier_id].append(ln)

        today = await org_today(db, org_id)
        created = []
        for supplier_id, group in groups.items():
            supplier = await get_owned(db, Supplier, org_id, supplier_id, "Supplier")
            lead = (
                await db.execute(
                    select(func.max(SupplierItem.lead_time_days)).where(
                        SupplierItem.org_id == org_id,
                        SupplierItem.supplier_id == supplier_id,
                        SupplierItem.item_id.in_([ln.item_id for ln in group]),
                    )
                )
            ).scalar_one()
            lead = lead if lead is not None else supplier.default_lead_time_days
            expected = data.expected_date or pr.needed_by or today + timedelta(days=lead)
            po = await create_po(
                db,
                principal,
                supplier,
                expected,
                [
                    POLineIn(
                        item_id=ln.item_id, quantity=ln.quantity, unit_price=ln.suggested_unit_price
                    )
                    for ln in group
                ],
                notes=f"From requisition {pr.number}",
                requisition_id=pr.id,
            )
            for ln in group:
                ln.po_id = po.id
            created.append(po)
        pr.status = R.CONVERTED
        pr.version += 1
        await _audit(db, principal, pr, "convert", purchase_orders=[p.po_number for p in created])
        await db.flush()
        for po in created:
            await db.refresh(po)
        body = {
            "requisition": (await _one(db, principal, pr)).model_dump(mode="json"),
            "purchase_orders": [
                p.model_dump(mode="json") for p in await pos_out(db, org_id, created, principal)
            ],
        }
        await db.commit()
        return JSONResponse(body, status_code=201)

    return await run_with_retry(db, work)
