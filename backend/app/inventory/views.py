"""Builders that turn ORM rows into API responses (shared by the inventory routers)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dbtypes import m2
from app.inventory.ledger import ItemInfo
from app.inventory.models import (
    Category,
    InventoryBalance,
    Item,
    StockPolicy,
    StockTransaction,
    Warehouse,
)
from app.inventory.schemas import (
    BalanceBrief,
    BalanceOut,
    ItemOut,
    ItemRef,
    TransactionOut,
    UomRef,
    WarehouseRef,
)
from app.inventory.status import balance_status


async def category_paths(db: AsyncSession, org_id: uuid.UUID) -> dict[uuid.UUID, tuple[str, int]]:
    """id -> ("Yarn / Cotton", depth). Categories are few, so they are resolved in memory."""
    rows = (await db.execute(select(Category).where(Category.org_id == org_id))).scalars().all()
    by_id = {c.id: c for c in rows}
    out: dict[uuid.UUID, tuple[str, int]] = {}

    def resolve(cid: uuid.UUID, seen: frozenset[uuid.UUID] = frozenset()) -> tuple[str, int]:
        if cid in out:
            return out[cid]
        cat = by_id[cid]
        if cat.parent_id is None or cat.parent_id in seen or cat.parent_id not in by_id:
            result = (cat.name, 1)
        else:
            parent_path, depth = resolve(cat.parent_id, seen | {cid})
            result = (f"{parent_path} / {cat.name}", depth + 1)
        out[cid] = result
        return result

    for cid in by_id:
        resolve(cid)
    return out


def item_ref(info: ItemInfo) -> ItemRef:
    return ItemRef(id=info.item.id, sku=info.item.sku, name=info.item.name, uom=info.uom_code)


def warehouse_ref(wh: Warehouse) -> WarehouseRef:
    return WarehouseRef(id=wh.id, code=wh.code, name=wh.name)


def item_out(item: Item, uom_code: str, paths: dict[uuid.UUID, tuple[str, int]]) -> ItemOut:
    path = paths[item.category_id][0] if item.category_id in paths else None
    return ItemOut(
        id=item.id,
        sku=item.sku,
        name=item.name,
        item_type=item.item_type,
        category_id=item.category_id,
        category_path=path,
        base_uom=UomRef(id=item.base_uom_id, code=uom_code),
        standard_cost=item.standard_cost,
        description=item.description,
        attributes=item.attributes or {},
        data_source=item.data_source,
        is_active=item.is_active,
        version=item.version,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def balance_out(
    bal: InventoryBalance, info: ItemInfo, wh: Warehouse, policy: StockPolicy | None
) -> BalanceOut:
    reorder = policy.reorder_level if policy else None
    safety = policy.safety_stock if policy else None
    return BalanceOut(
        item=item_ref(info),
        warehouse=warehouse_ref(wh),
        on_hand=bal.on_hand,
        reserved=bal.reserved,
        available=bal.on_hand - bal.reserved,
        reorder_level=reorder,
        safety_stock=safety,
        status=balance_status(bal.on_hand, bal.reserved, reorder, safety),
        value=m2(bal.on_hand * (info.item.standard_cost or Decimal(0))),
        updated_at=bal.updated_at,
    )


def balance_brief(bal: InventoryBalance, policy: StockPolicy | None) -> BalanceBrief:
    return BalanceBrief(
        item_id=bal.item_id,
        warehouse_id=bal.warehouse_id,
        on_hand=bal.on_hand,
        reserved=bal.reserved,
        available=bal.on_hand - bal.reserved,
        status=balance_status(
            bal.on_hand,
            bal.reserved,
            policy.reorder_level if policy else None,
            policy.safety_stock if policy else None,
        ),
    )


def txn_out(
    txn: StockTransaction,
    items: dict[uuid.UUID, ItemInfo],
    warehouses: dict[uuid.UUID, Warehouse],
    reversed_by: uuid.UUID | None = None,
) -> TransactionOut:
    return TransactionOut(
        id=txn.id,
        txn_type=txn.txn_type,
        direction=txn.direction,
        quantity=txn.quantity,
        balance_after=txn.balance_after,
        unit_cost=txn.unit_cost,
        item=item_ref(items[txn.item_id]),
        warehouse=warehouse_ref(warehouses[txn.warehouse_id]),
        reference_type=txn.reference_type,
        reference_id=txn.reference_id,
        transfer_group_id=txn.transfer_group_id,
        reversal_of_id=txn.reversal_of_id,
        reversed_by_id=reversed_by,
        reason_code=txn.reason_code,
        notes=txn.notes,
        data_source=txn.data_source,
        occurred_at=txn.occurred_at,
        posted_at=txn.posted_at,
        created_by=txn.created_by,
    )
