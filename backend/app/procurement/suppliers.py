"""Suppliers, their catalogue (what they sell, at what price and lead time), price history
and delivery performance."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crud import check_version, get_owned, org_today
from app.core.deps import PageParams, Principal, require_permission
from app.core.errors import AppError, not_found
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import ItemInfo, load_items
from app.inventory.models import Item, Uom
from app.inventory.router import get_usable_uom
from app.inventory.schemas import UomRef
from app.inventory.views import item_ref
from app.platform.audit import record_audit
from app.procurement.models import (
    PriceSource,
    Supplier,
    SupplierDelivery,
    SupplierItem,
    SupplierPriceHistory,
)
from app.procurement.schemas import (
    PriceHistoryOut,
    SupplierCreate,
    SupplierItemIn,
    SupplierItemOut,
    SupplierOut,
    SupplierPerformance,
    SupplierRef,
    SupplierUpdate,
)

router = APIRouter(tags=["Procurement: suppliers"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
_read = require_permission(Permission.SUPPLIERS_READ)
_write = require_permission(Permission.SUPPLIERS_WRITE)

PERFORMANCE_WINDOW_DAYS = 730
MIN_DELIVERIES = 5
_FIELDS = (
    "name", "gstin", "contact_name", "email", "phone", "address", "payment_terms_days",
    "default_lead_time_days", "notes", "is_active",
)  # fmt: skip


def supplier_ref(s: Supplier) -> SupplierRef:
    return SupplierRef(id=s.id, code=s.code, name=s.name)


def _out(s: Supplier, item_count: int = 0) -> SupplierOut:
    return SupplierOut(
        id=s.id,
        code=s.code,
        name=s.name,
        gstin=s.gstin,
        contact_name=s.contact_name,
        email=s.email,
        phone=s.phone,
        address=s.address,
        payment_terms_days=s.payment_terms_days,
        default_lead_time_days=s.default_lead_time_days,
        notes=s.notes,
        is_active=s.is_active,
        data_source=s.data_source,
        version=s.version,
        created_at=s.created_at,
        updated_at=s.updated_at,
        item_count=item_count,
    )


def _snapshot(s: Supplier) -> dict[str, Any]:
    return {f: getattr(s, f) for f in _FIELDS}


def _item_count(org_id: uuid.UUID) -> Any:
    return (
        select(func.count())
        .where(
            SupplierItem.org_id == org_id,
            SupplierItem.supplier_id == Supplier.id,
            SupplierItem.is_active.is_(True),
        )
        .correlate(Supplier)
        .scalar_subquery()
    )


@router.get("/suppliers", response_model=Page[SupplierOut], responses=_ERRORS, summary="Suppliers")
async def list_suppliers(
    page: PageParams = Depends(),
    q: str | None = Query(None, max_length=100, description="Search code, name or GSTIN"),
    item_id: uuid.UUID | None = Query(None, description="Only suppliers that sell this item"),
    include_inactive: bool = False,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[SupplierOut]:
    org_id = principal.org_id
    conditions: list[Any] = [Supplier.org_id == org_id]
    if q:
        pattern = f"%{q.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Supplier.code).like(pattern),
                func.lower(Supplier.name).like(pattern),
                func.lower(Supplier.gstin).like(pattern),
            )
        )
    if item_id:
        conditions.append(
            Supplier.id.in_(
                select(SupplierItem.supplier_id).where(
                    SupplierItem.org_id == org_id,
                    SupplierItem.item_id == item_id,
                    SupplierItem.is_active.is_(True),
                )
            )
        )
    if not include_inactive:
        conditions.append(Supplier.is_active.is_(True))
    total = (
        await db.execute(select(func.count()).select_from(Supplier).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(Supplier, _item_count(org_id))
            .where(*conditions)
            .order_by(Supplier.code)
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).all()
    return Page.build([_out(s, n) for s, n in rows], total, page)


@router.post(
    "/suppliers",
    response_model=SupplierOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Register a supplier",
)
async def create_supplier(
    data: SupplierCreate, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> SupplierOut:
    org_id = principal.org_id
    taken = (
        await db.execute(
            select(Supplier.id).where(Supplier.org_id == org_id, Supplier.code == data.code)
        )
    ).first()
    if taken:
        raise AppError(409, "DUPLICATE_CODE", f"Supplier code {data.code} is already used.")
    values = data.model_dump(exclude={"code", "name"}, exclude_none=True)
    supplier = Supplier(
        org_id=org_id,
        code=data.code,
        name=data.name.strip(),
        created_by=principal.user_id,
        **values,
    )
    db.add(supplier)
    await db.flush()
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="supplier.create",
        entity_type="supplier",
        entity_id=supplier.id,
        after={"code": supplier.code, "name": supplier.name, "gstin": supplier.gstin},
    )
    await db.commit()
    await db.refresh(supplier)
    return _out(supplier)


@router.get(
    "/suppliers/{supplier_id}", response_model=SupplierOut, responses=_ERRORS, summary="Supplier"
)
async def get_supplier(
    supplier_id: uuid.UUID,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> SupplierOut:
    row = (
        await db.execute(
            select(Supplier, _item_count(principal.org_id)).where(
                Supplier.org_id == principal.org_id, Supplier.id == supplier_id
            )
        )
    ).first()
    if row is None:
        raise not_found("Supplier")
    return _out(row[0], row[1])


@router.patch(
    "/suppliers/{supplier_id}",
    response_model=SupplierOut,
    responses=_ERRORS,
    summary="Update a supplier",
)
async def update_supplier(
    supplier_id: uuid.UUID,
    data: SupplierUpdate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> SupplierOut:
    org_id = principal.org_id
    supplier = await get_owned(db, Supplier, org_id, supplier_id, "Supplier", for_update=True)
    check_version(supplier, data.version, "supplier")
    before = _snapshot(supplier)
    for field, value in data.model_dump(exclude_unset=True, exclude={"version"}).items():
        if value is None and field in ("name", "payment_terms_days", "default_lead_time_days"):
            continue
        if value is None and field == "is_active":
            continue
        setattr(supplier, field, value.strip() if field == "name" else value)
    after = _snapshot(supplier)
    if after != before:
        supplier.version += 1
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="supplier.update",
            entity_type="supplier",
            entity_id=supplier.id,
            before=before,
            after=after,
        )
        await db.commit()
        await db.refresh(supplier)
    return await get_supplier(supplier.id, principal, db)


# ── Catalogue ────────────────────────────────────────────────────────────────


async def _uom_refs(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, UomRef]:
    ids.discard(None)  # type: ignore[arg-type]
    if not ids:
        return {}
    rows = await db.execute(select(Uom.id, Uom.code).where(Uom.id.in_(ids)))
    return {uid: UomRef(id=uid, code=code) for uid, code in rows}


def _supplier_item_out(
    si: SupplierItem, s: Supplier, info: ItemInfo, uoms: dict[uuid.UUID, UomRef]
) -> SupplierItemOut:
    return SupplierItemOut(
        supplier=supplier_ref(s),
        item=item_ref(info),
        supplier_sku=si.supplier_sku,
        purchase_uom=uoms.get(si.purchase_uom_id) if si.purchase_uom_id else None,
        conversion_to_base=si.conversion_to_base,
        unit_price=si.unit_price,
        moq_base=si.moq_base,
        order_multiple_base=si.order_multiple_base,
        lead_time_days=si.lead_time_days,
        capacity_per_week_base=si.capacity_per_week_base,
        is_preferred=si.is_preferred,
        valid_from=si.valid_from,
        valid_to=si.valid_to,
        is_active=si.is_active,
        version=si.version,
        updated_at=si.updated_at,
    )


async def catalogue_rows(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    supplier_id: uuid.UUID | None = None,
    item_id: uuid.UUID | None = None,
) -> list[SupplierItemOut]:
    conditions: list[Any] = [SupplierItem.org_id == org_id]
    if supplier_id:
        conditions.append(SupplierItem.supplier_id == supplier_id)
    if item_id:
        conditions.append(SupplierItem.item_id == item_id)
    rows = (
        await db.execute(
            select(SupplierItem, Supplier)
            .join(
                Supplier, and_(Supplier.id == SupplierItem.supplier_id, Supplier.org_id == org_id)
            )
            .where(*conditions)
            .order_by(SupplierItem.item_id, SupplierItem.unit_price)
        )
    ).all()
    items = await load_items(db, org_id, {si.item_id for si, _ in rows})
    uoms = await _uom_refs(db, {si.purchase_uom_id for si, _ in rows if si.purchase_uom_id})
    out = [_supplier_item_out(si, s, items[si.item_id], uoms) for si, s in rows]
    return sorted(out, key=lambda r: (r.item.sku, r.unit_price, r.supplier.code))


@router.get(
    "/suppliers/{supplier_id}/items",
    response_model=list[SupplierItemOut],
    responses=_ERRORS,
    summary="What a supplier sells",
)
async def list_supplier_items(
    supplier_id: uuid.UUID,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> list[SupplierItemOut]:
    await get_owned(db, Supplier, principal.org_id, supplier_id, "Supplier")
    return await catalogue_rows(db, principal.org_id, supplier_id=supplier_id)


@router.get(
    "/items/{item_id}/supplier-offers",
    response_model=list[SupplierItemOut],
    responses=_ERRORS,
    summary="Every supplier's terms for one item",
)
async def list_item_offers(
    item_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> list[SupplierItemOut]:
    await get_owned(db, Item, principal.org_id, item_id, "Item")
    return await catalogue_rows(db, principal.org_id, item_id=item_id)


async def upsert_supplier_item(
    db: AsyncSession,
    principal: Principal,
    supplier: Supplier,
    item: Item,
    data: SupplierItemIn,
    *,
    price_source: PriceSource = PriceSource.CATALOGUE,
    source_id: uuid.UUID | None = None,
    audit: bool = True,
    record_price: bool = True,
) -> SupplierItem:
    org_id = principal.org_id
    today = await org_today(db, org_id)
    if data.purchase_uom_id:
        await get_usable_uom(db, org_id, data.purchase_uom_id)
    existing = (
        await db.execute(
            select(SupplierItem)
            .where(
                SupplierItem.org_id == org_id,
                SupplierItem.supplier_id == supplier.id,
                SupplierItem.item_id == item.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if existing is not None and data.version is None and audit:
        raise AppError(
            400,
            "VERSION_REQUIRED",
            "This supplier already lists the item; send its current version to change it.",
            {"current_version": existing.version},
        )
    if existing is not None and data.version is not None:
        check_version(existing, data.version, "catalogue entry")
    if data.is_preferred:
        # One preferred supplier per item: demote the others first (partial unique index).
        await db.execute(
            update(SupplierItem)
            .where(
                SupplierItem.org_id == org_id,
                SupplierItem.item_id == item.id,
                SupplierItem.supplier_id != supplier.id,
                SupplierItem.is_preferred.is_(True),
            )
            .values(is_preferred=False, version=SupplierItem.version + 1)
        )
        await db.flush()
    values = data.model_dump(exclude={"version", "valid_from"})
    values["valid_from"] = data.valid_from or (existing.valid_from if existing else today)
    old_price = existing.unit_price if existing else None
    if existing is None:
        si = SupplierItem(org_id=org_id, supplier_id=supplier.id, item_id=item.id, **values)
        db.add(si)
    else:
        si = existing
        for k, v in values.items():
            setattr(si, k, v)
        si.version += 1
    await db.flush()
    if record_price and (old_price is None or old_price != si.unit_price):
        db.add(
            SupplierPriceHistory(
                org_id=org_id,
                supplier_id=supplier.id,
                item_id=item.id,
                unit_price=si.unit_price,
                effective_date=data.valid_from or today,
                source=price_source,
                source_id=source_id,
            )
        )
    if audit:
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="supplier_item.set",
            entity_type="supplier",
            entity_id=supplier.id,
            before={"unit_price": f"{old_price:.4f}"} if old_price is not None else None,
            after={
                "item": item.sku,
                "unit_price": f"{si.unit_price:.4f}",
                "lead_time_days": si.lead_time_days,
                "moq_base": f"{si.moq_base:.4f}",
                "is_preferred": si.is_preferred,
            },
        )
    return si


@router.put(
    "/suppliers/{supplier_id}/items/{item_id}",
    response_model=SupplierItemOut,
    responses=_ERRORS,
    summary="Add or change what a supplier charges for an item",
)
async def put_supplier_item(
    supplier_id: uuid.UUID,
    item_id: uuid.UUID,
    data: SupplierItemIn,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> SupplierItemOut:
    org_id = principal.org_id
    supplier = await get_owned(db, Supplier, org_id, supplier_id, "Supplier")
    item = await get_owned(db, Item, org_id, item_id, "Item")
    si = await upsert_supplier_item(db, principal, supplier, item, data)
    await db.commit()
    await db.refresh(si)
    info = (await load_items(db, org_id, [item_id]))[item_id]
    uoms = await _uom_refs(db, {si.purchase_uom_id} if si.purchase_uom_id else set())
    return _supplier_item_out(si, supplier, info, uoms)


@router.delete(
    "/suppliers/{supplier_id}/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ERRORS,
    summary="Remove an item from a supplier's catalogue (price history is kept)",
)
async def delete_supplier_item(
    supplier_id: uuid.UUID,
    item_id: uuid.UUID,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> Response:
    org_id = principal.org_id
    result = await db.execute(
        delete(SupplierItem).where(
            SupplierItem.org_id == org_id,
            SupplierItem.supplier_id == supplier_id,
            SupplierItem.item_id == item_id,
        )
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise not_found("Catalogue entry")
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="supplier_item.delete",
        entity_type="supplier",
        entity_id=supplier_id,
        before={"item_id": str(item_id)},
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/items/{item_id}/price-history",
    response_model=list[PriceHistoryOut],
    responses=_ERRORS,
    summary="Prices paid, quoted and listed for an item",
)
async def price_history(
    item_id: uuid.UUID,
    supplier_id: uuid.UUID | None = None,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> list[PriceHistoryOut]:
    org_id = principal.org_id
    await get_owned(db, Item, org_id, item_id, "Item")
    stmt = (
        select(SupplierPriceHistory, Supplier)
        .join(
            Supplier,
            and_(Supplier.id == SupplierPriceHistory.supplier_id, Supplier.org_id == org_id),
        )
        .where(SupplierPriceHistory.org_id == org_id, SupplierPriceHistory.item_id == item_id)
    )
    if supplier_id:
        stmt = stmt.where(SupplierPriceHistory.supplier_id == supplier_id)
    rows = (
        await db.execute(
            stmt.order_by(
                SupplierPriceHistory.effective_date.desc(), SupplierPriceHistory.created_at.desc()
            ).limit(500)
        )
    ).all()
    return [
        PriceHistoryOut(
            supplier=supplier_ref(s),
            unit_price=p.unit_price,
            effective_date=p.effective_date,
            source=p.source,
            source_id=p.source_id,
            created_at=p.created_at,
        )
        for p, s in rows
    ]


# ── Performance ──────────────────────────────────────────────────────────────


def _ratio(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value)).quantize(Decimal("0.0001"))


async def performance(
    db: AsyncSession, org_id: uuid.UUID, supplier_id: uuid.UUID
) -> SupplierPerformance:
    """Delivery reliability over the last two years (Phase 1 §6.4). Lateness counts days
    between the promised date and the first receipt; early deliveries count as on time."""
    today = await org_today(db, org_id)
    start = today - timedelta(days=PERFORMANCE_WINDOW_DAYS)
    d = SupplierDelivery
    late = func.greatest(d.lateness_days, 0)
    in_window = and_(
        d.org_id == org_id,
        d.supplier_id == supplier_id,
        d.first_receipt_date.is_not(None),
        d.first_receipt_date >= start,
    )
    count, on_time, p50, p90, accepted, rejected = (
        await db.execute(
            select(
                func.count(),
                func.avg(case((d.lateness_days <= 0, 1), else_=0)),
                func.percentile_cont(0.5).within_group(late),
                func.percentile_cont(0.9).within_group(late),
                func.coalesce(func.sum(d.qty_accepted), 0),
                func.coalesce(func.sum(d.qty_rejected), 0),
            ).where(in_window)
        )
    ).one()
    ordered_closed, accepted_closed = (
        await db.execute(
            select(func.sum(d.qty_ordered), func.sum(d.qty_accepted)).where(
                in_window, d.closed.is_(True)
            )
        )
    ).one()
    open_lines = (
        await db.execute(
            select(func.count()).where(
                d.org_id == org_id, d.supplier_id == supplier_id, d.closed.is_(False)
            )
        )
    ).scalar_one()
    notes = [
        f"Window: deliveries first received on or after {start.isoformat()}.",
        "Lateness = first receipt date − promised date; early counts as on time (0 days).",
    ]
    if count < MIN_DELIVERIES:
        notes.append(
            f"Only {count} deliveries in the window; at least {MIN_DELIVERIES} are needed "
            "before these figures are reliable."
        )
    total_received = accepted + rejected
    return SupplierPerformance(
        supplier_id=supplier_id,
        window_days=PERFORMANCE_WINDOW_DAYS,
        window_start=start,
        deliveries=count,
        min_deliveries=MIN_DELIVERIES,
        sufficient_data=count >= MIN_DELIVERIES,
        on_time_rate=_ratio(on_time),
        median_lateness_days=_ratio(p50),
        p90_lateness_days=_ratio(p90),
        fill_rate=_ratio(accepted_closed / ordered_closed) if ordered_closed else None,
        rejected_share=_ratio(rejected / total_received) if total_received else None,
        open_lines=open_lines,
        notes=notes,
    )


@router.get(
    "/suppliers/{supplier_id}/performance",
    response_model=SupplierPerformance,
    responses=_ERRORS,
    summary="On-time rate, lateness percentiles, fill rate and rejections",
)
async def supplier_performance(
    supplier_id: uuid.UUID,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> SupplierPerformance:
    await get_owned(db, Supplier, principal.org_id, supplier_id, "Supplier")
    return await performance(db, principal.org_id, supplier_id)
