"""Inventory master data: units, categories, items (+ unit conversions) and warehouses."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crud import check_version, field_error, get_owned
from app.core.dbtypes import q4
from app.core.deps import PageParams, Principal, require_permission
from app.core.errors import AppError, not_found
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import ItemInfo, load_items
from app.inventory.models import (
    Category,
    InventoryBalance,
    Item,
    ItemType,
    ItemUomConversion,
    StockPolicy,
    StockTransaction,
    Uom,
    Warehouse,
)
from app.inventory.schemas import (
    CategoryCreate,
    CategoryOut,
    ConversionIn,
    ConversionOut,
    ItemCreate,
    ItemDetail,
    ItemOut,
    ItemUpdate,
    PolicyOut,
    SupplierOfferSummary,
    UomCreate,
    UomOut,
    WarehouseCreate,
    WarehouseOut,
    WarehouseUpdate,
)
from app.inventory.views import balance_out, category_paths, item_out, warehouse_ref
from app.platform.audit import record_audit

router = APIRouter(tags=["Inventory: master data"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
_read = require_permission(Permission.ITEMS_READ)
_write = require_permission(Permission.ITEMS_WRITE)
_wh_write = require_permission(Permission.WAREHOUSES_WRITE)
MAX_CATEGORY_DEPTH = 3


# ── Units of measure ─────────────────────────────────────────────────────────


def _uom_out(u: Uom) -> UomOut:
    return UomOut(
        id=u.id, code=u.code, name=u.name, dimension=u.dimension, is_global=u.org_id is None
    )


async def get_usable_uom(db: AsyncSession, org_id: uuid.UUID, uom_id: uuid.UUID) -> Uom:
    uom = (
        await db.execute(
            select(Uom).where(Uom.id == uom_id, or_(Uom.org_id.is_(None), Uom.org_id == org_id))
        )
    ).scalar_one_or_none()
    if uom is None:
        raise not_found("Unit of measure")
    return uom


@router.get("/uoms", response_model=list[UomOut], responses=_ERRORS, summary="Units of measure")
async def list_uoms(
    principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> list[UomOut]:
    rows = (
        await db.execute(
            select(Uom)
            .where(or_(Uom.org_id.is_(None), Uom.org_id == principal.org_id))
            .order_by(Uom.dimension, Uom.code)
        )
    ).scalars()
    return [_uom_out(u) for u in rows]


@router.post(
    "/uoms",
    response_model=UomOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Add an organisation-specific unit",
)
async def create_uom(
    data: UomCreate, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> UomOut:
    clash = (
        await db.execute(
            select(Uom.id).where(
                Uom.code == data.code, or_(Uom.org_id.is_(None), Uom.org_id == principal.org_id)
            )
        )
    ).first()
    if clash:
        raise AppError(409, "DUPLICATE_CODE", f"A unit with code '{data.code}' already exists.")
    uom = Uom(org_id=principal.org_id, code=data.code, name=data.name, dimension=data.dimension)
    db.add(uom)
    await db.flush()
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="uom.create",
        entity_type="uom",
        entity_id=uom.id,
        after=data.model_dump(mode="json"),
    )
    await db.commit()
    return _uom_out(uom)


# ── Categories ───────────────────────────────────────────────────────────────


def _category_out(c: Category, paths: dict[uuid.UUID, tuple[str, int]]) -> CategoryOut:
    path, depth = paths[c.id]
    return CategoryOut(id=c.id, name=c.name, parent_id=c.parent_id, path=path, depth=depth)


@router.get(
    "/categories", response_model=list[CategoryOut], responses=_ERRORS, summary="Item categories"
)
async def list_categories(
    principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> list[CategoryOut]:
    rows = (await db.execute(select(Category).where(Category.org_id == principal.org_id))).scalars()
    paths = await category_paths(db, principal.org_id)
    return sorted((_category_out(c, paths) for c in rows), key=lambda c: c.path.lower())


@router.post(
    "/categories",
    response_model=CategoryOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a category (up to 3 levels deep)",
)
async def create_category(
    data: CategoryCreate, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> CategoryOut:
    name = data.name.strip()
    paths = await category_paths(db, principal.org_id)
    if data.parent_id is not None:
        if data.parent_id not in paths:
            raise not_found("Parent category")
        if paths[data.parent_id][1] >= MAX_CATEGORY_DEPTH:
            raise field_error(
                ["parent_id"], f"Categories can be at most {MAX_CATEGORY_DEPTH} levels deep."
            )
    same_level = (
        Category.parent_id.is_(None)
        if data.parent_id is None
        else Category.parent_id == data.parent_id
    )
    sibling = (
        await db.execute(
            select(Category.id).where(
                Category.org_id == principal.org_id,
                same_level,
                func.lower(Category.name) == name.lower(),
            )
        )
    ).first()
    if sibling:
        raise AppError(409, "DUPLICATE_NAME", f"'{name}' already exists at this level.")
    cat = Category(org_id=principal.org_id, parent_id=data.parent_id, name=name)
    db.add(cat)
    await db.flush()
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="category.create",
        entity_type="category",
        entity_id=cat.id,
        after={"name": name, "parent_id": str(data.parent_id) if data.parent_id else None},
    )
    await db.commit()
    return _category_out(cat, await category_paths(db, principal.org_id))


async def ensure_category(db: AsyncSession, org_id: uuid.UUID, category_id: uuid.UUID) -> None:
    found = (
        await db.execute(
            select(Category.id).where(Category.id == category_id, Category.org_id == org_id)
        )
    ).first()
    if not found:
        raise not_found("Category")


# ── Items ────────────────────────────────────────────────────────────────────


def _item_snapshot(item: Item) -> dict[str, Any]:
    return {
        "sku": item.sku,
        "name": item.name,
        "item_type": item.item_type.value,
        "category_id": str(item.category_id) if item.category_id else None,
        "base_uom_id": str(item.base_uom_id),
        "standard_cost": f"{item.standard_cost:.4f}",
        "description": item.description,
        "attributes": item.attributes,
        "is_active": item.is_active,
    }


async def _sku_taken(
    db: AsyncSession, org_id: uuid.UUID, sku: str, exclude: uuid.UUID | None = None
) -> bool:
    stmt = select(Item.id).where(Item.org_id == org_id, Item.sku == sku)
    if exclude:
        stmt = stmt.where(Item.id != exclude)
    return (await db.execute(stmt)).first() is not None


def _duplicate_sku(sku: str) -> AppError:
    return AppError(
        409, "DUPLICATE_SKU", f"SKU {sku} is already used by another item.", {"sku": sku}
    )


async def _has_transactions(db: AsyncSession, org_id: uuid.UUID, item_id: uuid.UUID) -> bool:
    return bool(
        (
            await db.execute(
                select(
                    exists().where(
                        StockTransaction.org_id == org_id, StockTransaction.item_id == item_id
                    )
                )
            )
        ).scalar_one()
    )


@router.get("/items", response_model=Page[ItemOut], responses=_ERRORS, summary="List items")
async def list_items(
    page: PageParams = Depends(),
    q: str | None = Query(None, max_length=100, description="Search SKU or name"),
    item_type: list[ItemType] | None = Query(None),
    category_id: uuid.UUID | None = None,
    is_active: bool | None = None,
    sort: Literal["sku", "name", "-updated_at"] = "sku",
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[ItemOut]:
    conditions = [Item.org_id == principal.org_id]
    if q:
        pattern = f"%{q.strip().lower()}%"
        conditions.append(
            or_(func.lower(Item.sku).like(pattern), func.lower(Item.name).like(pattern))
        )
    if item_type:
        conditions.append(Item.item_type.in_(item_type))
    if category_id:
        conditions.append(Item.category_id == category_id)
    if is_active is not None:
        conditions.append(Item.is_active.is_(is_active))
    order = {
        "sku": (Item.sku,),
        "name": (Item.name, Item.sku),
        "-updated_at": (Item.updated_at.desc(), Item.sku),
    }[sort]
    total = (
        await db.execute(select(func.count()).select_from(Item).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(Item, Uom.code)
            .join(Uom, Uom.id == Item.base_uom_id)
            .where(*conditions)
            .order_by(*order)
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).all()
    paths = await category_paths(db, principal.org_id)
    return Page.build([item_out(i, code, paths) for i, code in rows], total, page)


@router.post(
    "/items",
    response_model=ItemOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create an item (product or material)",
)
async def create_item(
    data: ItemCreate, principal: Principal = Depends(_write), db: AsyncSession = Depends(get_db)
) -> ItemOut:
    uom = await get_usable_uom(db, principal.org_id, data.base_uom_id)
    if data.category_id:
        await ensure_category(db, principal.org_id, data.category_id)
    if await _sku_taken(db, principal.org_id, data.sku):
        raise _duplicate_sku(data.sku)
    item = Item(
        org_id=principal.org_id,
        sku=data.sku,
        name=data.name.strip(),
        item_type=data.item_type,
        category_id=data.category_id,
        base_uom_id=uom.id,
        standard_cost=data.standard_cost,
        description=data.description,
        attributes=data.attributes,
        created_by=principal.user_id,
    )
    db.add(item)
    try:
        await db.flush()
    except IntegrityError as exc:  # concurrent create with the same SKU
        await db.rollback()
        raise _duplicate_sku(data.sku) from exc
    await db.refresh(item)
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="item.create",
        entity_type="item",
        entity_id=item.id,
        after=_item_snapshot(item),
    )
    await db.commit()
    return item_out(item, uom.code, await category_paths(db, principal.org_id))


@router.get("/items/{item_id}", response_model=ItemDetail, responses=_ERRORS, summary="Item detail")
async def get_item(
    item_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> ItemDetail:
    from app.procurement.models import Supplier, SupplierItem

    org_id = principal.org_id
    infos = await load_items(db, org_id, [item_id])
    if item_id not in infos:
        raise not_found("Item")
    info = infos[item_id]
    paths = await category_paths(db, org_id)

    policy_join = and_(
        StockPolicy.org_id == org_id,
        StockPolicy.item_id == InventoryBalance.item_id,
        StockPolicy.warehouse_id == InventoryBalance.warehouse_id,
    )
    bal_rows = (
        await db.execute(
            select(InventoryBalance, Warehouse, StockPolicy)
            .join(
                Warehouse,
                and_(Warehouse.id == InventoryBalance.warehouse_id, Warehouse.org_id == org_id),
            )
            .outerjoin(StockPolicy, policy_join)
            .where(InventoryBalance.org_id == org_id, InventoryBalance.item_id == item_id)
            .order_by(Warehouse.code)
        )
    ).all()
    pol_rows = (
        await db.execute(
            select(StockPolicy, Warehouse)
            .join(
                Warehouse,
                and_(Warehouse.id == StockPolicy.warehouse_id, Warehouse.org_id == org_id),
            )
            .where(StockPolicy.org_id == org_id, StockPolicy.item_id == item_id)
            .order_by(Warehouse.code)
        )
    ).all()
    sup_rows = (
        await db.execute(
            select(SupplierItem, Supplier)
            .join(
                Supplier,
                and_(Supplier.id == SupplierItem.supplier_id, Supplier.org_id == org_id),
            )
            .where(
                SupplierItem.org_id == org_id,
                SupplierItem.item_id == item_id,
                SupplierItem.is_active.is_(True),
            )
            .order_by(SupplierItem.is_preferred.desc(), SupplierItem.unit_price, Supplier.code)
        )
    ).all()

    base = item_out(info.item, info.uom_code, paths)
    return ItemDetail(
        **base.model_dump(),
        balances=[balance_out(b, info, w, p) for b, w, p in bal_rows],
        policies=[
            PolicyOut(
                item_id=p.item_id,
                warehouse=warehouse_ref(w),
                reorder_level=p.reorder_level,
                safety_stock=p.safety_stock,
                max_stock=p.max_stock,
                reorder_qty=p.reorder_qty,
                updated_at=p.updated_at,
            )
            for p, w in pol_rows
        ],
        conversions=await _conversions(db, org_id, item_id),
        suppliers=[
            SupplierOfferSummary(
                supplier_id=s.id,
                supplier_code=s.code,
                supplier_name=s.name,
                unit_price=si.unit_price,
                moq_base=si.moq_base,
                lead_time_days=si.lead_time_days,
                is_preferred=si.is_preferred,
            )
            for si, s in sup_rows
        ],
        has_transactions=await _has_transactions(db, org_id, item_id),
    )


@router.patch(
    "/items/{item_id}", response_model=ItemOut, responses=_ERRORS, summary="Update an item"
)
async def update_item(
    item_id: uuid.UUID,
    data: ItemUpdate,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> ItemOut:
    org_id = principal.org_id
    item = await get_owned(db, Item, org_id, item_id, "Item", for_update=True)
    check_version(item, data.version, "item")
    before = _item_snapshot(item)
    changes = data.model_dump(exclude_unset=True, exclude={"version"})

    if changes.get("sku") and changes["sku"] != item.sku:
        if await _sku_taken(db, org_id, changes["sku"], exclude=item.id):
            raise _duplicate_sku(changes["sku"])
        item.sku = changes["sku"]
    if changes.get("name"):
        item.name = changes["name"].strip()
    if changes.get("item_type"):
        item.item_type = changes["item_type"]
    if "category_id" in changes:
        if changes["category_id"] is not None:
            await ensure_category(db, org_id, changes["category_id"])
        item.category_id = changes["category_id"]
    if changes.get("base_uom_id") and changes["base_uom_id"] != item.base_uom_id:
        if await _has_transactions(db, org_id, item.id):
            raise AppError(
                409,
                "BASE_UOM_LOCKED",
                "The base unit can't change once stock has been posted: quantities in the "
                "ledger are recorded in it.",
            )
        await get_usable_uom(db, org_id, changes["base_uom_id"])
        item.base_uom_id = changes["base_uom_id"]
    if changes.get("standard_cost") is not None:
        item.standard_cost = changes["standard_cost"]
    if "description" in changes:
        item.description = changes["description"]
    if changes.get("attributes") is not None:
        item.attributes = changes["attributes"]
    if changes.get("is_active") is not None:
        item.is_active = changes["is_active"]

    after = _item_snapshot(item)
    if after != before:
        item.version += 1
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="item.update",
            entity_type="item",
            entity_id=item.id,
            before=before,
            after=after,
        )
        await db.commit()
        await db.refresh(item)
    info = (await load_items(db, org_id, [item.id]))[item.id]
    return item_out(info.item, info.uom_code, await category_paths(db, org_id))


# ── Unit conversions ─────────────────────────────────────────────────────────


async def _conversions(
    db: AsyncSession, org_id: uuid.UUID, item_id: uuid.UUID
) -> list[ConversionOut]:
    rows = (
        await db.execute(
            select(ItemUomConversion, Uom.code)
            .join(Uom, Uom.id == ItemUomConversion.uom_id)
            .where(ItemUomConversion.org_id == org_id, ItemUomConversion.item_id == item_id)
            .order_by(Uom.code)
        )
    ).all()
    return [
        ConversionOut(uom_id=c.uom_id, uom_code=code, factor_to_base=c.factor_to_base)
        for c, code in rows
    ]


@router.get(
    "/items/{item_id}/uom-conversions",
    response_model=list[ConversionOut],
    responses=_ERRORS,
    summary="Alternative units for an item",
)
async def list_conversions(
    item_id: uuid.UUID, principal: Principal = Depends(_read), db: AsyncSession = Depends(get_db)
) -> list[ConversionOut]:
    await get_owned(db, Item, principal.org_id, item_id, "Item")
    return await _conversions(db, principal.org_id, item_id)


@router.put(
    "/items/{item_id}/uom-conversions",
    response_model=list[ConversionOut],
    responses=_ERRORS,
    summary="Set (add or change) one unit conversion",
)
async def set_conversion(
    item_id: uuid.UUID,
    data: ConversionIn,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> list[ConversionOut]:
    org_id = principal.org_id
    item = await get_owned(db, Item, org_id, item_id, "Item", for_update=True)
    uom = await get_usable_uom(db, org_id, data.uom_id)
    if uom.id == item.base_uom_id:
        raise field_error(["uom_id"], "The base unit converts to itself; choose another unit.")
    await db.execute(
        insert(ItemUomConversion)
        .values(org_id=org_id, item_id=item.id, uom_id=uom.id, factor_to_base=data.factor_to_base)
        .on_conflict_do_update(
            index_elements=[ItemUomConversion.item_id, ItemUomConversion.uom_id],
            set_={"factor_to_base": data.factor_to_base},
        )
    )
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="item.conversion.set",
        entity_type="item",
        entity_id=item.id,
        after={"uom": uom.code, "factor_to_base": f"{data.factor_to_base:.6f}"},
    )
    await db.commit()
    return await _conversions(db, org_id, item.id)


@router.delete(
    "/items/{item_id}/uom-conversions/{uom_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ERRORS,
    summary="Remove a unit conversion",
)
async def delete_conversion(
    item_id: uuid.UUID,
    uom_id: uuid.UUID,
    principal: Principal = Depends(_write),
    db: AsyncSession = Depends(get_db),
) -> Response:
    org_id = principal.org_id
    await get_owned(db, Item, org_id, item_id, "Item")
    result = await db.execute(
        delete(ItemUomConversion).where(
            ItemUomConversion.org_id == org_id,
            ItemUomConversion.item_id == item_id,
            ItemUomConversion.uom_id == uom_id,
        )
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise not_found("Unit conversion")
    await record_audit(
        db,
        org_id=org_id,
        user_id=principal.user_id,
        action="item.conversion.delete",
        entity_type="item",
        entity_id=item_id,
        before={"uom_id": str(uom_id)},
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def uom_factor(
    db: AsyncSession, org_id: uuid.UUID, info: ItemInfo, uom_id: uuid.UUID | None, loc: list[Any]
) -> Decimal:
    """Base units per one `uom_id` for this item (1 when it is the base unit)."""
    if uom_id is None or uom_id == info.item.base_uom_id:
        return Decimal(1)
    factor = (
        await db.execute(
            select(ItemUomConversion.factor_to_base).where(
                ItemUomConversion.org_id == org_id,
                ItemUomConversion.item_id == info.item.id,
                ItemUomConversion.uom_id == uom_id,
            )
        )
    ).scalar_one_or_none()
    if factor is None:
        raise field_error(
            loc,
            f"{info.item.sku} has no conversion for this unit. Add one on the item first.",
            "UNKNOWN_UOM_CONVERSION",
        )
    return factor


async def to_base_quantity(
    db: AsyncSession,
    org_id: uuid.UUID,
    info: ItemInfo,
    quantity: Decimal,
    uom_id: uuid.UUID | None,
    loc: list[Any] | None = None,
) -> Decimal:
    """Convert a quantity in `uom_id` to the item's base unit (FR-INV-03)."""
    return q4(quantity * await uom_factor(db, org_id, info, uom_id, loc or ["uom_id"]))


# ── Warehouses ───────────────────────────────────────────────────────────────


def _wh_snapshot(wh: Warehouse) -> dict[str, Any]:
    return {"code": wh.code, "name": wh.name, "address": wh.address, "is_active": wh.is_active}


@router.get(
    "/warehouses", response_model=Page[WarehouseOut], responses=_ERRORS, summary="Warehouses"
)
async def list_warehouses(
    page: PageParams = Depends(),
    is_active: bool | None = None,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Page[WarehouseOut]:
    conditions = [Warehouse.org_id == principal.org_id]
    if is_active is not None:
        conditions.append(Warehouse.is_active.is_(is_active))
    total = (
        await db.execute(select(func.count()).select_from(Warehouse).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(Warehouse)
            .where(*conditions)
            .order_by(Warehouse.code)
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).scalars()
    return Page.build([WarehouseOut.model_validate(w) for w in rows], total, page)


@router.post(
    "/warehouses",
    response_model=WarehouseOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a warehouse",
)
async def create_warehouse(
    data: WarehouseCreate,
    principal: Principal = Depends(_wh_write),
    db: AsyncSession = Depends(get_db),
) -> WarehouseOut:
    taken = (
        await db.execute(
            select(Warehouse.id).where(
                Warehouse.org_id == principal.org_id, Warehouse.code == data.code
            )
        )
    ).first()
    if taken:
        raise AppError(409, "DUPLICATE_CODE", f"Warehouse code {data.code} is already used.")
    wh = Warehouse(
        org_id=principal.org_id, code=data.code, name=data.name.strip(), address=data.address
    )
    db.add(wh)
    await db.flush()
    await db.refresh(wh)
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="warehouse.create",
        entity_type="warehouse",
        entity_id=wh.id,
        after=_wh_snapshot(wh),
    )
    await db.commit()
    return WarehouseOut.model_validate(wh)


@router.get(
    "/warehouses/{warehouse_id}",
    response_model=WarehouseOut,
    responses=_ERRORS,
    summary="Warehouse",
)
async def get_warehouse(
    warehouse_id: uuid.UUID,
    principal: Principal = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> WarehouseOut:
    return WarehouseOut.model_validate(
        await get_owned(db, Warehouse, principal.org_id, warehouse_id, "Warehouse")
    )


@router.patch(
    "/warehouses/{warehouse_id}",
    response_model=WarehouseOut,
    responses=_ERRORS,
    summary="Update or deactivate a warehouse",
)
async def update_warehouse(
    warehouse_id: uuid.UUID,
    data: WarehouseUpdate,
    principal: Principal = Depends(_wh_write),
    db: AsyncSession = Depends(get_db),
) -> WarehouseOut:
    wh = await get_owned(
        db, Warehouse, principal.org_id, warehouse_id, "Warehouse", for_update=True
    )
    check_version(wh, data.version, "warehouse")
    before = _wh_snapshot(wh)
    if data.name is not None:
        wh.name = data.name.strip()
    if "address" in data.model_fields_set:
        wh.address = data.address
    if data.is_active is not None:
        wh.is_active = data.is_active
    after = _wh_snapshot(wh)
    if after != before:
        wh.version += 1
        await record_audit(
            db,
            org_id=principal.org_id,
            user_id=principal.user_id,
            action="warehouse.update",
            entity_type="warehouse",
            entity_id=wh.id,
            before=before,
            after=after,
        )
        await db.commit()
        await db.refresh(wh)
    return WarehouseOut.model_validate(wh)
