"""/api/v1/production: lines, holidays, BOMs, production orders, postings, requirements."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import idempotency
from app.core.crud import check_version, field_error, get_owned, run_with_retry
from app.core.deps import PageParams, Principal, get_principal, require_permission
from app.core.errors import AppError
from app.core.numbering import next_number
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import PostResult, load_items
from app.inventory.models import Item, ItemType
from app.inventory.stock_router import posting_response, require_any
from app.inventory.views import item_ref
from app.platform.audit import record_audit
from app.production import service
from app.production.models import (
    Bom,
    BomLine,
    Holiday,
    ProductionLine,
    ProductionOrder,
    ProductionStatus,
)
from app.production.requirements import per_unit_need
from app.production.schemas import (
    BomCreate,
    BomLineOut,
    BomOut,
    BomSummary,
    ConsumeIn,
    HolidayCreate,
    HolidayOut,
    OutputIn,
    ProductionLineCreate,
    ProductionLineOut,
    ProductionLineUpdate,
    ProductionOrderCreate,
    ProductionOrderOut,
    ProductionOrderUpdate,
    ProductionPostingOut,
    RequirementsOut,
    VersionComment,
)

router = APIRouter(prefix="/production", tags=["Production"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
_read = require_permission(Permission.PRODUCTION_READ)
_write = require_permission(Permission.PRODUCTION_WRITE)
PRODUCIBLE = (ItemType.FINISHED_GOOD, ItemType.SEMI_FINISHED)


# ── Lines ────────────────────────────────────────────────────────────────────


def _line_out(ln: ProductionLine) -> ProductionLineOut:
    return ProductionLineOut(
        id=ln.id,
        code=ln.code,
        name=ln.name,
        capacity_units_per_day=ln.capacity_units_per_day,
        working_days=list(ln.working_days),
        is_active=ln.is_active,
        data_source=ln.data_source,
        version=ln.version,
        created_at=ln.created_at,
    )


@router.get("/lines", response_model=list[ProductionLineOut], responses=_ERRORS, summary="Lines")
async def list_lines(
    include_inactive: bool = False,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> list[ProductionLineOut]:
    stmt = select(ProductionLine).where(ProductionLine.org_id == principal.org_id)
    if not include_inactive:
        stmt = stmt.where(ProductionLine.is_active.is_(True))
    return [
        _line_out(ln) for ln in (await db.execute(stmt.order_by(ProductionLine.code))).scalars()
    ]


@router.post(
    "/lines",
    response_model=ProductionLineOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a production line",
)
async def create_line(
    data: ProductionLineCreate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> ProductionLineOut:
    taken = (
        await db.execute(
            select(ProductionLine.id).where(
                ProductionLine.org_id == principal.org_id, ProductionLine.code == data.code
            )
        )
    ).first()
    if taken:
        raise AppError(409, "DUPLICATE_CODE", f"Line code {data.code} is already used.")
    line = ProductionLine(
        org_id=principal.org_id,
        code=data.code,
        name=data.name.strip(),
        capacity_units_per_day=data.capacity_units_per_day,
        working_days=data.working_days,
    )
    db.add(line)
    await db.flush()
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="production_line.create",
        entity_type="production_line",
        entity_id=line.id,
        after={"code": line.code, "capacity_units_per_day": f"{line.capacity_units_per_day:.4f}"},
    )
    await db.commit()
    await db.refresh(line)
    return _line_out(line)


@router.patch(
    "/lines/{line_id}", response_model=ProductionLineOut, responses=_ERRORS, summary="Update a line"
)
async def update_line(
    line_id: uuid.UUID,
    data: ProductionLineUpdate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> ProductionLineOut:
    line = await get_owned(
        db, ProductionLine, principal.org_id, line_id, "Production line", for_update=True
    )
    check_version(line, data.version, "line")
    changes = data.model_dump(exclude_unset=True, exclude={"version"})
    before = {
        "name": line.name,
        "capacity_units_per_day": f"{line.capacity_units_per_day:.4f}",
        "working_days": list(line.working_days),
        "is_active": line.is_active,
    }
    for field in ("name", "capacity_units_per_day", "working_days", "is_active"):
        if changes.get(field) is not None:
            setattr(line, field, changes[field])
    after = {
        "name": line.name,
        "capacity_units_per_day": f"{line.capacity_units_per_day:.4f}",
        "working_days": list(line.working_days),
        "is_active": line.is_active,
    }
    if after != before:
        line.version += 1
        await record_audit(
            db,
            org_id=principal.org_id,
            user_id=principal.user_id,
            action="production_line.update",
            entity_type="production_line",
            entity_id=line.id,
            before=before,
            after=after,
        )
        await db.commit()
        await db.refresh(line)
    return _line_out(line)


# ── Holidays ─────────────────────────────────────────────────────────────────


@router.get(
    "/holidays", response_model=list[HolidayOut], responses=_ERRORS, summary="Non-working days"
)
async def list_holidays(
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> list[HolidayOut]:
    stmt = select(Holiday).where(Holiday.org_id == principal.org_id)
    if date_from:
        stmt = stmt.where(Holiday.date >= date_from)
    if date_to:
        stmt = stmt.where(Holiday.date <= date_to)
    rows = (await db.execute(stmt.order_by(Holiday.date).limit(1000))).scalars()
    return [HolidayOut(id=h.id, date=h.date, name=h.name, line_id=h.line_id) for h in rows]


@router.post(
    "/holidays",
    response_model=HolidayOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Add a holiday (factory-wide or for one line)",
)
async def create_holiday(
    data: HolidayCreate, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> HolidayOut:
    if data.line_id:
        await get_owned(db, ProductionLine, principal.org_id, data.line_id, "Production line")
    clash = select(Holiday.id).where(Holiday.org_id == principal.org_id, Holiday.date == data.date)
    clash = clash.where(
        Holiday.line_id == data.line_id if data.line_id else Holiday.line_id.is_(None)
    )
    if (await db.execute(clash)).first():
        raise AppError(409, "DUPLICATE_HOLIDAY", f"{data.date} is already a holiday.")
    h = Holiday(
        org_id=principal.org_id, date=data.date, name=data.name.strip(), line_id=data.line_id
    )
    db.add(h)
    await db.flush()
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="holiday.create",
        entity_type="holiday",
        entity_id=h.id,
        after={"date": data.date.isoformat(), "name": h.name},
    )
    await db.commit()
    return HolidayOut(id=h.id, date=h.date, name=h.name, line_id=h.line_id)


@router.delete(
    "/holidays/{holiday_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ERRORS,
    summary="Remove a holiday",
)
async def delete_holiday(
    holiday_id: uuid.UUID,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> Response:
    h = await get_owned(db, Holiday, principal.org_id, holiday_id, "Holiday")
    await db.delete(h)
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="holiday.delete",
        entity_type="holiday",
        entity_id=holiday_id,
        before={"date": h.date.isoformat(), "name": h.name},
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── BOMs ─────────────────────────────────────────────────────────────────────


async def _bom_out(db: AsyncSession, org_id: uuid.UUID, bom: Bom) -> BomOut:
    lines = await service.bom_lines(db, org_id, bom.id)
    items = await load_items(db, org_id, {bom.item_id} | {ln.component_item_id for ln in lines})
    return BomOut(
        id=bom.id,
        item=item_ref(items[bom.item_id]),
        version=bom.version,
        output_quantity=bom.output_quantity,
        is_active=bom.is_active,
        notes=bom.notes,
        data_source=bom.data_source,
        created_at=bom.created_at,
        lines=[
            BomLineOut(
                line_no=ln.line_no,
                component=item_ref(items[ln.component_item_id]),
                qty_per_output=ln.qty_per_output,
                scrap_pct=ln.scrap_pct,
                qty_per_unit=per_unit_need(ln.qty_per_output, bom.output_quantity, ln.scrap_pct),
                notes=ln.notes,
            )
            for ln in lines
        ],
    )


@router.get("/boms", response_model=Page[BomSummary], responses=_ERRORS, summary="List BOMs")
async def list_boms(
    page: PageParams = Depends(),
    item_id: uuid.UUID | None = None,
    active_only: bool = False,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[BomSummary]:
    org_id = principal.org_id
    conditions: list[Any] = [Bom.org_id == org_id]
    if item_id:
        conditions.append(Bom.item_id == item_id)
    if active_only:
        conditions.append(Bom.is_active.is_(True))
    total = (
        await db.execute(select(func.count()).select_from(Bom).where(*conditions))
    ).scalar_one()
    line_count = (
        select(func.count())
        .where(BomLine.org_id == org_id, BomLine.bom_id == Bom.id)
        .correlate(Bom)
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            select(Bom, line_count, Item.sku)
            .join(Item, Item.id == Bom.item_id)
            .where(*conditions)
            .order_by(Item.sku, Bom.version.desc())
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).all()
    items = await load_items(db, org_id, {b.item_id for b, _, _ in rows})
    return Page.build(
        [
            BomSummary(
                id=b.id,
                item=item_ref(items[b.item_id]),
                version=b.version,
                output_quantity=b.output_quantity,
                is_active=b.is_active,
                line_count=n,
                data_source=b.data_source,
                created_at=b.created_at,
            )
            for b, n, _ in rows
        ],
        total,
        page,
    )


async def _activate(db: AsyncSession, org_id: uuid.UUID, bom: Bom) -> None:
    await db.execute(
        update(Bom)
        .where(Bom.org_id == org_id, Bom.item_id == bom.item_id, Bom.id != bom.id)
        .values(is_active=False)
    )
    await db.flush()
    bom.is_active = True


@router.post(
    "/boms",
    response_model=BomOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a new BOM version for an item",
)
async def create_bom(
    data: BomCreate, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> BomOut:
    org_id = principal.org_id
    # Lock the output item so concurrent creations get distinct version numbers.
    item = await get_owned(db, Item, org_id, data.item_id, "Item", for_update=True)
    if item.item_type not in PRODUCIBLE:
        raise field_error(
            ["item_id"], "Only finished goods and semi-finished items have a BOM.", "INVALID_BOM"
        )
    component_ids = [ln.component_item_id for ln in data.lines]
    if item.id in component_ids:
        raise field_error(["lines"], "An item can't be a component of itself.", "INVALID_BOM")
    components = await load_items(db, org_id, component_ids)
    for i, cid in enumerate(component_ids):
        if cid not in components:
            raise field_error(["lines", i, "component_item_id"], "Unknown item.", "NOT_FOUND")
    version = (
        await db.execute(
            select(func.coalesce(func.max(Bom.version), 0)).where(
                Bom.org_id == org_id, Bom.item_id == item.id
            )
        )
    ).scalar_one() + 1
    bom = Bom(
        org_id=org_id,
        item_id=item.id,
        version=version,
        output_quantity=data.output_quantity,
        is_active=False,
        notes=data.notes,
        created_by=principal.user_id,
    )
    db.add(bom)
    await db.flush()
    for n, ln in enumerate(data.lines, start=1):
        db.add(
            BomLine(
                org_id=org_id,
                bom_id=bom.id,
                line_no=n,
                component_item_id=ln.component_item_id,
                qty_per_output=ln.qty_per_output,
                scrap_pct=ln.scrap_pct,
                notes=ln.notes,
            )
        )
    await db.flush()
    if data.activate:
        await _activate(db, org_id, bom)
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="bom.create",
        entity_type="bom",
        entity_id=bom.id,
        after={
            "item": item.sku,
            "version": version,
            "active": data.activate,
            "lines": [
                {
                    "component": components[ln.component_item_id].item.sku,
                    "qty_per_output": f"{ln.qty_per_output:.4f}",
                    "scrap_pct": f"{ln.scrap_pct:.3f}",
                }
                for ln in data.lines
            ],
        },
    )
    await db.commit()
    await db.refresh(bom)
    return await _bom_out(db, org_id, bom)


@router.get("/boms/{bom_id}", response_model=BomOut, responses=_ERRORS, summary="One BOM version")
async def get_bom(
    bom_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> BomOut:
    bom = await get_owned(db, Bom, principal.org_id, bom_id, "BOM")
    return await _bom_out(db, principal.org_id, bom)


@router.post(
    "/boms/{bom_id}/activate",
    response_model=BomOut,
    responses=_ERRORS,
    summary="Make this version the active one (released orders keep theirs)",
)
async def activate_bom(
    bom_id: uuid.UUID, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> BomOut:
    org_id = principal.org_id
    bom = await get_owned(db, Bom, org_id, bom_id, "BOM")
    await get_owned(db, Item, org_id, bom.item_id, "Item", for_update=True)
    if not bom.is_active:
        await _activate(db, org_id, bom)
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="bom.activate",
            entity_type="bom",
            entity_id=bom.id,
            after={"version": bom.version},
        )
        await db.commit()
        await db.refresh(bom)
    return await _bom_out(db, org_id, bom)


# ── Orders ───────────────────────────────────────────────────────────────────


@router.get(
    "/orders", response_model=Page[ProductionOrderOut], responses=_ERRORS, summary="List orders"
)
async def list_orders(
    page: PageParams = Depends(),
    status_filter: list[ProductionStatus] | None = Query(None, alias="status"),
    item_id: uuid.UUID | None = None,
    line_id: uuid.UUID | None = None,
    planned_from: date | None = None,
    planned_to: date | None = None,
    q: str | None = Query(None, max_length=64, description="Order number"),
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[ProductionOrderOut]:
    conditions: list[Any] = [ProductionOrder.org_id == principal.org_id]
    if status_filter:
        conditions.append(ProductionOrder.status.in_(status_filter))
    if item_id:
        conditions.append(ProductionOrder.item_id == item_id)
    if line_id:
        conditions.append(ProductionOrder.line_id == line_id)
    if planned_from:
        conditions.append(ProductionOrder.planned_end >= planned_from)
    if planned_to:
        conditions.append(ProductionOrder.planned_start <= planned_to)
    if q:
        conditions.append(ProductionOrder.number.ilike(f"%{q.strip()}%"))
    total = (
        await db.execute(select(func.count()).select_from(ProductionOrder).where(*conditions))
    ).scalar_one()
    orders = list(
        (
            await db.execute(
                select(ProductionOrder)
                .where(*conditions)
                .order_by(
                    ProductionOrder.planned_start,
                    ProductionOrder.priority,
                    ProductionOrder.number,
                )
                .offset(page.offset)
                .limit(page.page_size)
            )
        ).scalars()
    )
    return Page.build(
        await service.orders_out(db, principal.org_id, orders, principal), total, page
    )


@router.post(
    "/orders",
    response_model=ProductionOrderOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a production order",
)
async def create_order(
    data: ProductionOrderCreate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> ProductionOrderOut:
    org_id = principal.org_id
    item = await get_owned(db, Item, org_id, data.item_id, "Item")
    if item.item_type not in PRODUCIBLE:
        raise field_error(
            ["item_id"],
            "Only finished goods and semi-finished items are produced.",
            "NOT_PRODUCIBLE",
        )
    if not item.is_active:
        raise AppError(409, "ITEM_INACTIVE", f"{item.sku} is inactive.")
    await service.ensure_line_and_warehouse(db, org_id, data.line_id, data.warehouse_id)
    order = ProductionOrder(
        org_id=org_id,
        number=await next_number(db, org_id, "production_order", data.planned_start),
        item_id=item.id,
        line_id=data.line_id,
        warehouse_id=data.warehouse_id,
        quantity=data.quantity,
        planned_start=data.planned_start,
        planned_end=data.planned_end,
        priority=data.priority,
        status=ProductionStatus.DRAFT if data.as_draft else ProductionStatus.PLANNED,
        notes=data.notes,
        created_by=principal.user_id,
    )
    db.add(order)
    await db.flush()
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="production_order.create",
        entity_type="production_order",
        entity_id=order.id,
        after={
            "number": order.number,
            "item": item.sku,
            "quantity": f"{order.quantity:.4f}",
            "status": order.status.value,
        },
    )
    out = await service.order_out(db, org_id, order, principal)
    await db.commit()
    return out


@router.get(
    "/orders/{order_id}", response_model=ProductionOrderOut, responses=_ERRORS, summary="One order"
)
async def get_order(
    order_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> ProductionOrderOut:
    order = await get_owned(db, ProductionOrder, principal.org_id, order_id, "Production order")
    return (await service.orders_out(db, principal.org_id, [order], principal))[0]


@router.patch(
    "/orders/{order_id}",
    response_model=ProductionOrderOut,
    responses=_ERRORS,
    summary="Change an order (quantity and warehouse only before release)",
)
async def update_order(
    order_id: uuid.UUID,
    data: ProductionOrderUpdate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> ProductionOrderOut:
    org_id = principal.org_id
    order = await get_owned(
        db, ProductionOrder, org_id, order_id, "Production order", for_update=True
    )
    check_version(order, data.version, "production order")
    if order.status in (ProductionStatus.COMPLETED, ProductionStatus.CANCELLED):
        raise AppError(409, "ORDER_CLOSED", f"{order.number} is {order.status.value}.")
    changes = {
        k: v
        for k, v in data.model_dump(exclude_unset=True, exclude={"version"}).items()
        if v is not None or k == "notes"
    }
    released = order.status in service.RUNNING
    for field in ("quantity", "warehouse_id"):
        if field in changes and changes[field] != getattr(order, field) and released:
            raise AppError(
                409,
                "ORDER_RELEASED",
                f"{order.number} is released: its {field.replace('_id', '')} can't change. "
                "Cancel it and create a new order instead.",
            )
    start = changes.get("planned_start", order.planned_start)
    end = changes.get("planned_end", order.planned_end)
    if end < start:
        raise field_error(["planned_end"], "planned_end can't be before planned_start.")
    line_id = changes.get("line_id", order.line_id)
    warehouse_id = changes.get("warehouse_id", order.warehouse_id)
    if line_id != order.line_id or warehouse_id != order.warehouse_id:
        await service.ensure_line_and_warehouse(db, org_id, line_id, warehouse_id)
    before = {k: str(getattr(order, k)) for k in changes}
    for k, v in changes.items():
        setattr(order, k, v)
    after = {k: str(getattr(order, k)) for k in changes}
    if after != before:
        order.version += 1
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="production_order.update",
            entity_type="production_order",
            entity_id=order.id,
            before=before,
            after=after,
        )
    out = await service.order_out(db, org_id, order, principal)
    await db.commit()
    return out


async def _transition(
    db: AsyncSession,
    principal: Principal,
    order_id: uuid.UUID,
    data: VersionComment,
    action: Callable[[ProductionOrder], Awaitable[None]],
) -> ProductionOrderOut:
    org_id = principal.org_id

    async def work() -> ProductionOrderOut:
        order = await get_owned(
            db, ProductionOrder, org_id, order_id, "Production order", for_update=True
        )
        check_version(order, data.version, "production order")
        await action(order)
        out = await service.order_out(db, org_id, order, principal)
        await db.commit()
        return out

    return await run_with_retry(db, work)


def _transition_route(name: str, summary: str) -> None:
    async def endpoint(
        order_id: uuid.UUID,
        data: VersionComment,
        principal: Principal = Depends(_write),
        db: AsyncSession = Depends(get_db),
    ) -> ProductionOrderOut:
        async def act(order: ProductionOrder) -> None:
            if name == "plan":
                await service.plan(db, principal, order)
            elif name == "release":
                await service.release(db, principal, order)
            elif name == "reserve":
                await service.reserve(db, principal, order)
            elif name == "start":
                await service.start(db, principal, order)
            elif name == "complete":
                await service.complete(db, principal, order, data.comment)
            else:
                await service.cancel(db, principal, order, data.comment)

        return await _transition(db, principal, order_id, data, act)

    endpoint.__name__ = f"{name}_order"
    router.add_api_route(
        f"/orders/{{order_id}}/{name}",
        endpoint,
        methods=["POST"],
        response_model=ProductionOrderOut,
        responses=_ERRORS,
        summary=summary,
    )


_transition_route("plan", "Draft → planned")
_transition_route("release", "Freeze the BOM and reserve available materials")
_transition_route("reserve", "Reserve stock that has become available since release")
_transition_route("start", "Mark as in progress")
_transition_route("complete", "Close the order; unused reservations are released")
_transition_route("cancel", "Cancel (draft, planned or released); reservations are released")


async def _posting(
    request: Request,
    principal: Principal,
    db: AsyncSession,
    order_id: uuid.UUID,
    body: dict[str, Any],
    version: int | None,
    post: Callable[[ProductionOrder], Awaitable[PostResult]],
) -> Any:
    require_any(principal, (Permission.STOCK_POST, Permission.STOCK_POST_PRODUCTION))
    org_id = principal.org_id

    async def work() -> Any:
        claim = await idempotency.claim(
            db, request, org_id=org_id, user_id=principal.user_id, body=body, required=True
        )
        if claim and claim.replay:
            return claim.replay
        order = await get_owned(
            db, ProductionOrder, org_id, order_id, "Production order", for_update=True
        )
        if version is not None:
            check_version(order, version, "production order")
        result = await post(order)
        out = {
            "posting": await posting_response(db, org_id, result),
            "order": (await service.order_out(db, org_id, order, principal)).model_dump(
                mode="json"
            ),
        }
        await idempotency.store_response(
            db, claim, org_id=org_id, user_id=principal.user_id, status_code=201, body=out
        )
        await db.commit()
        return JSONResponse(out, status_code=201)

    return await run_with_retry(db, work)


@router.post(
    "/orders/{order_id}/output",
    response_model=ProductionPostingOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Report finished output (by default also consumes components per the BOM)",
)
async def report_output(
    order_id: uuid.UUID,
    data: OutputIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
) -> Any:
    async def post(order: ProductionOrder) -> PostResult:
        return await service.report_output(
            db,
            principal,
            order,
            data.quantity,
            backflush=data.backflush,
            occurred_at=data.occurred_at,
            notes=data.notes,
        )

    body = {"order_id": str(order_id), **data.model_dump(mode="json")}
    return await _posting(request, principal, db, order_id, body, data.version, post)


@router.post(
    "/orders/{order_id}/consume",
    response_model=ProductionPostingOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Record component consumption",
)
async def consume(
    order_id: uuid.UUID,
    data: ConsumeIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
) -> Any:
    async def post(order: ProductionOrder) -> PostResult:
        return await service.consume(
            db,
            principal,
            order,
            {ln.item_id: ln.quantity for ln in data.lines},
            occurred_at=data.occurred_at,
            notes=data.notes,
        )

    body = {"order_id": str(order_id), **data.model_dump(mode="json")}
    return await _posting(request, principal, db, order_id, body, data.version, post)


@router.get(
    "/orders/{order_id}/requirements",
    response_model=RequirementsOut,
    responses=_ERRORS,
    summary="Material requirements: needed, reserved, free, shortfall and net of open POs",
)
async def order_requirements(
    order_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> RequirementsOut:
    order = await get_owned(db, ProductionOrder, principal.org_id, order_id, "Production order")
    return await service.requirements(db, principal.org_id, order)
