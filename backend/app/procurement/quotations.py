"""Supplier quotations, compared on price per base unit (a quote per 50 kg bag and a quote
per kg become comparable)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crud import check_version, field_error, get_owned, org_today
from app.core.dbtypes import m2, q4
from app.core.deps import PageParams, Principal, require_permission
from app.core.errors import AppError
from app.core.numbering import next_number
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import load_items
from app.inventory.models import Item, Uom
from app.inventory.router import uom_factor
from app.inventory.schemas import UomRef
from app.inventory.views import item_ref
from app.platform.audit import record_audit
from app.procurement.models import (
    PriceSource,
    Quotation,
    QuotationLine,
    QuotationStatus,
    Supplier,
    SupplierItem,
    SupplierPriceHistory,
)
from app.procurement.schemas import (
    AcceptQuotationIn,
    QuotationCreate,
    QuotationLineOut,
    QuotationOut,
    QuotationUpdate,
    QuoteComparison,
    QuoteComparisonRow,
    RejectQuotationIn,
    SupplierItemIn,
)
from app.procurement.suppliers import supplier_ref, upsert_supplier_item

router = APIRouter(prefix="/procurement/quotations", tags=["Procurement: quotations"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
_read = require_permission(Permission.SUPPLIERS_READ)
_write = require_permission(Permission.QUOTATIONS_WRITE)
MAX_COMPARE = 5


async def quotations_out(
    db: AsyncSession, org_id: uuid.UUID, quotes: list[Quotation], today: date
) -> list[QuotationOut]:
    if not quotes:
        return []
    lines: dict[uuid.UUID, list[QuotationLine]] = defaultdict(list)
    for ln in (
        await db.execute(
            select(QuotationLine)
            .where(
                QuotationLine.org_id == org_id,
                QuotationLine.quotation_id.in_([q.id for q in quotes]),
            )
            .order_by(QuotationLine.quotation_id, QuotationLine.line_no)
        )
    ).scalars():
        lines[ln.quotation_id].append(ln)
    all_lines = [ln for ls in lines.values() for ln in ls]
    items = await load_items(db, org_id, {ln.item_id for ln in all_lines})
    uoms = {
        u.id: UomRef(id=u.id, code=u.code)
        for u in (
            await db.execute(select(Uom).where(Uom.id.in_({ln.uom_id for ln in all_lines})))
        ).scalars()
    }
    suppliers = {
        s.id: s
        for s in (
            await db.execute(
                select(Supplier).where(
                    Supplier.org_id == org_id, Supplier.id.in_({q.supplier_id for q in quotes})
                )
            )
        ).scalars()
    }
    out = []
    for q in quotes:
        ls = lines.get(q.id, [])
        line_outs = [
            QuotationLineOut(
                line_no=ln.line_no,
                item=item_ref(items[ln.item_id]),
                quantity=ln.quantity,
                uom=uoms[ln.uom_id],
                uom_factor=ln.uom_factor,
                unit_price=ln.unit_price,
                unit_price_base=ln.unit_price_base,
                quantity_base=q4(ln.quantity * ln.uom_factor),
                line_amount=m2(ln.quantity * ln.unit_price),
                lead_time_days=ln.lead_time_days,
                moq_base=ln.moq_base,
            )
            for ln in ls
        ]
        out.append(
            QuotationOut(
                id=q.id,
                number=q.number,
                supplier=supplier_ref(suppliers[q.supplier_id]),
                supplier_reference=q.supplier_reference,
                quote_date=q.quote_date,
                valid_until=q.valid_until,
                status=q.status,
                is_expired=q.valid_until < today,
                notes=q.notes,
                data_source=q.data_source,
                version=q.version,
                created_at=q.created_at,
                total_amount=m2(sum((lo.line_amount for lo in line_outs), Decimal(0))),
                lines=line_outs,
            )
        )
    return out


async def _one(db: AsyncSession, org_id: uuid.UUID, q: Quotation) -> QuotationOut:
    await db.flush()
    await db.refresh(q)
    return (await quotations_out(db, org_id, [q], await org_today(db, org_id)))[0]


@router.get("", response_model=Page[QuotationOut], responses=_ERRORS, summary="List quotations")
async def list_quotations(
    page: PageParams = Depends(),
    supplier_id: uuid.UUID | None = None,
    item_id: uuid.UUID | None = None,
    status_filter: list[QuotationStatus] | None = Query(None, alias="status"),
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[QuotationOut]:
    org_id = principal.org_id
    conditions: list[Any] = [Quotation.org_id == org_id]
    if supplier_id:
        conditions.append(Quotation.supplier_id == supplier_id)
    if item_id:
        conditions.append(
            Quotation.id.in_(
                select(QuotationLine.quotation_id).where(
                    QuotationLine.org_id == org_id, QuotationLine.item_id == item_id
                )
            )
        )
    if status_filter:
        conditions.append(Quotation.status.in_(status_filter))
    total = (
        await db.execute(select(func.count()).select_from(Quotation).where(*conditions))
    ).scalar_one()
    quotes = list(
        (
            await db.execute(
                select(Quotation)
                .where(*conditions)
                .order_by(Quotation.quote_date.desc(), Quotation.number.desc())
                .offset(page.offset)
                .limit(page.page_size)
            )
        ).scalars()
    )
    today = await org_today(db, org_id)
    return Page.build(await quotations_out(db, org_id, quotes, today), total, page)


@router.post(
    "",
    response_model=QuotationOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Record a quotation received from a supplier",
)
async def create_quotation(
    data: QuotationCreate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> QuotationOut:
    org_id = principal.org_id
    today = await org_today(db, org_id)
    if data.quote_date > today:
        raise field_error(["quote_date"], "The quote date can't be in the future.")
    await get_owned(db, Supplier, org_id, data.supplier_id, "Supplier")
    items = await load_items(db, org_id, [ln.item_id for ln in data.lines])
    q = Quotation(
        org_id=org_id,
        number=await next_number(db, org_id, "quotation", data.quote_date),
        supplier_id=data.supplier_id,
        supplier_reference=data.supplier_reference,
        quote_date=data.quote_date,
        valid_until=data.valid_until,
        notes=data.notes,
        created_by=principal.user_id,
    )
    db.add(q)
    await db.flush()
    for n, ln in enumerate(data.lines, start=1):
        info = items.get(ln.item_id)
        if info is None:
            raise field_error(["lines", n - 1, "item_id"], "Unknown item.", "NOT_FOUND")
        factor = await uom_factor(db, org_id, info, ln.uom_id, ["lines", n - 1, "uom_id"])
        db.add(
            QuotationLine(
                org_id=org_id,
                quotation_id=q.id,
                line_no=n,
                item_id=ln.item_id,
                quantity=ln.quantity,
                uom_id=ln.uom_id or info.item.base_uom_id,
                uom_factor=factor,
                unit_price=ln.unit_price,
                unit_price_base=q4(ln.unit_price / factor),
                lead_time_days=ln.lead_time_days,
                moq_base=ln.moq_base,
            )
        )
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="quotation.create",
        entity_type="quotation",
        entity_id=q.id,
        after={"number": q.number, "supplier_id": str(q.supplier_id), "lines": len(data.lines)},
    )
    out = await _one(db, org_id, q)
    await db.commit()
    return out


@router.get(
    "/compare",
    response_model=QuoteComparison,
    responses=_ERRORS,
    summary="Compare up to five quotations for one item, per base unit",
)
async def compare_quotations(
    item_id: uuid.UUID,
    ids: list[uuid.UUID] | None = Query(None, description="Default: the 5 most recent"),
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> QuoteComparison:
    org_id = principal.org_id
    today = await org_today(db, org_id)
    item = await get_owned(db, Item, org_id, item_id, "Item")
    info = (await load_items(db, org_id, [item.id]))[item.id]
    if ids is not None and not 1 <= len(set(ids)) <= MAX_COMPARE:
        raise field_error(["ids"], f"Compare between 1 and {MAX_COMPARE} quotations.")
    stmt = (
        select(Quotation, QuotationLine)
        .join(
            QuotationLine,
            and_(QuotationLine.quotation_id == Quotation.id, QuotationLine.org_id == org_id),
        )
        .where(Quotation.org_id == org_id, QuotationLine.item_id == item.id)
    )
    if ids:
        stmt = stmt.where(Quotation.id.in_(ids))
    rows = (
        await db.execute(
            stmt.order_by(Quotation.quote_date.desc(), Quotation.number.desc()).limit(MAX_COMPARE)
        )
    ).all()
    if ids and len({q.id for q, _ in rows}) != len(set(ids)):
        raise field_error(["ids"], "Every quotation must exist and quote this item.", "NOT_FOUND")
    suppliers = {
        s.id: s
        for s in (
            await db.execute(
                select(Supplier).where(
                    Supplier.org_id == org_id, Supplier.id.in_({q.supplier_id for q, _ in rows})
                )
            )
        ).scalars()
    }

    def eligible(q: Quotation) -> bool:
        return q.valid_until >= today and q.status != QuotationStatus.REJECTED

    ranked = sorted(
        (r for r in rows if eligible(r[0])), key=lambda r: (r[1].unit_price_base, r[0].quote_date)
    )
    rank = {r[0].id: n for n, r in enumerate(ranked, start=1)}
    best_price = ranked[0][1].unit_price_base if ranked else None
    notes = [f"Prices are compared per {info.uom_code} (the item's base unit)."]
    out_rows = []
    for q, ln in rows:
        diff = None
        if best_price is not None and best_price > 0:
            diff = ((ln.unit_price_base - best_price) / best_price * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        expired = q.valid_until < today
        if expired:
            notes.append(f"{q.number} expired on {q.valid_until.isoformat()} and isn't ranked.")
        elif q.status == QuotationStatus.REJECTED:
            notes.append(f"{q.number} was rejected and isn't ranked.")
        out_rows.append(
            QuoteComparisonRow(
                quotation_id=q.id,
                number=q.number,
                supplier=supplier_ref(suppliers[q.supplier_id]),
                quote_date=q.quote_date,
                valid_until=q.valid_until,
                status=q.status,
                is_expired=expired,
                quantity_base=q4(ln.quantity * ln.uom_factor),
                unit_price_base=ln.unit_price_base,
                lead_time_days=ln.lead_time_days,
                moq_base=ln.moq_base,
                rank=rank.get(q.id),
                is_best=rank.get(q.id) == 1,
                difference_vs_best_pct=diff,
            )
        )
    if not ranked and rows:
        notes.append("None of these quotations is currently valid.")
    out_rows.sort(key=lambda r: (r.rank is None, r.rank or 0, r.unit_price_base))
    return QuoteComparison(
        item=item_ref(info),
        compared_on=today,
        best_quotation_id=ranked[0][0].id if ranked else None,
        rows=out_rows,
        notes=notes,
    )


@router.get("/{quotation_id}", response_model=QuotationOut, responses=_ERRORS, summary="Quotation")
async def get_quotation(
    quotation_id: uuid.UUID,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> QuotationOut:
    q = await get_owned(db, Quotation, principal.org_id, quotation_id, "Quotation")
    return (await quotations_out(db, principal.org_id, [q], await org_today(db, principal.org_id)))[
        0
    ]


@router.patch(
    "/{quotation_id}", response_model=QuotationOut, responses=_ERRORS, summary="Edit a quotation"
)
async def update_quotation(
    quotation_id: uuid.UUID,
    data: QuotationUpdate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> QuotationOut:
    org_id = principal.org_id
    q = await get_owned(db, Quotation, org_id, quotation_id, "Quotation", for_update=True)
    check_version(q, data.version, "quotation")
    if q.status != QuotationStatus.RECEIVED:
        raise AppError(409, "QUOTATION_DECIDED", f"{q.number} is already {q.status.value}.")
    changes = data.model_dump(exclude_unset=True, exclude={"version"})
    if changes.get("valid_until") and changes["valid_until"] < q.quote_date:
        raise field_error(["valid_until"], "valid_until can't be before the quote date.")
    for k, v in changes.items():
        if k == "valid_until" and v is None:
            continue
        setattr(q, k, v)
    q.version += 1
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="quotation.update",
        entity_type="quotation",
        entity_id=q.id,
        after={k: str(v) for k, v in changes.items()},
    )
    out = await _one(db, org_id, q)
    await db.commit()
    return out


@router.post(
    "/{quotation_id}/accept",
    response_model=QuotationOut,
    responses=_ERRORS,
    summary="Accept: record the prices, and optionally update the supplier's catalogue",
)
async def accept_quotation(
    quotation_id: uuid.UUID,
    data: AcceptQuotationIn,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> QuotationOut:
    org_id = principal.org_id
    today = await org_today(db, org_id)
    q = await get_owned(db, Quotation, org_id, quotation_id, "Quotation", for_update=True)
    check_version(q, data.version, "quotation")
    if q.status != QuotationStatus.RECEIVED:
        raise AppError(409, "QUOTATION_DECIDED", f"{q.number} is already {q.status.value}.")
    if q.valid_until < today:
        raise AppError(
            409, "QUOTATION_EXPIRED", f"{q.number} expired on {q.valid_until.isoformat()}."
        )
    supplier = await get_owned(db, Supplier, org_id, q.supplier_id, "Supplier")
    lines = list(
        (
            await db.execute(
                select(QuotationLine)
                .where(QuotationLine.org_id == org_id, QuotationLine.quotation_id == q.id)
                .order_by(QuotationLine.line_no)
            )
        ).scalars()
    )
    for ln in lines:
        db.add(
            SupplierPriceHistory(
                org_id=org_id,
                supplier_id=q.supplier_id,
                item_id=ln.item_id,
                unit_price=ln.unit_price_base,
                effective_date=q.quote_date,
                source=PriceSource.QUOTATION,
                source_id=q.id,
            )
        )
    await db.flush()
    if data.update_catalogue:
        for ln in lines:
            item = await get_owned(db, Item, org_id, ln.item_id, "Item")
            existing = (
                await db.execute(
                    select(SupplierItem).where(
                        SupplierItem.org_id == org_id,
                        SupplierItem.supplier_id == supplier.id,
                        SupplierItem.item_id == item.id,
                    )
                )
            ).scalar_one_or_none()
            await upsert_supplier_item(
                db,
                principal,
                supplier,
                item,
                SupplierItemIn(
                    version=existing.version if existing else None,
                    supplier_sku=existing.supplier_sku if existing else None,
                    unit_price=ln.unit_price_base,
                    lead_time_days=(
                        ln.lead_time_days
                        if ln.lead_time_days is not None
                        else existing.lead_time_days
                        if existing
                        else supplier.default_lead_time_days
                    ),
                    moq_base=(
                        ln.moq_base
                        if ln.moq_base is not None
                        else existing.moq_base
                        if existing
                        else Decimal(0)
                    ),
                    order_multiple_base=existing.order_multiple_base if existing else Decimal(1),
                    capacity_per_week_base=existing.capacity_per_week_base if existing else None,
                    is_preferred=existing.is_preferred if existing else False,
                    valid_from=today,
                    valid_to=q.valid_until,
                ),
                price_source=PriceSource.QUOTATION,
                source_id=q.id,
                audit=False,
                record_price=False,  # the QUOTATION row above already records it
            )
    q.status = QuotationStatus.ACCEPTED
    q.version += 1
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="quotation.accept",
        entity_type="quotation",
        entity_id=q.id,
        after={"number": q.number, "catalogue_updated": data.update_catalogue},
    )
    out = await _one(db, org_id, q)
    await db.commit()
    return out


@router.post(
    "/{quotation_id}/reject", response_model=QuotationOut, responses=_ERRORS, summary="Reject"
)
async def reject_quotation(
    quotation_id: uuid.UUID,
    data: RejectQuotationIn,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> QuotationOut:
    org_id = principal.org_id
    q = await get_owned(db, Quotation, org_id, quotation_id, "Quotation", for_update=True)
    check_version(q, data.version, "quotation")
    if q.status != QuotationStatus.RECEIVED:
        raise AppError(409, "QUOTATION_DECIDED", f"{q.number} is already {q.status.value}.")
    q.status = QuotationStatus.REJECTED
    q.notes = "\n".join(
        filter(None, [q.notes, f"Rejected: {data.comment}" if data.comment else None])
    )
    q.version += 1
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="quotation.reject",
        entity_type="quotation",
        entity_id=q.id,
        after={"number": q.number, "comment": data.comment},
    )
    out = await _one(db, org_id, q)
    await db.commit()
    return out
