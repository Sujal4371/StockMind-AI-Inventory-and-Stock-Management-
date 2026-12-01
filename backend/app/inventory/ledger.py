"""The stock ledger: the only code that changes inventory balances (Phase 1 §7.5).

Every change goes through `post_movements` (on hand) or `reserve_available` /
`release_reservation` (reserved), which:

1. make sure a balance row exists for each (item, warehouse) touched;
2. lock those rows with SELECT ... FOR UPDATE **in a fixed order** (item_id, warehouse_id),
   so concurrent postings queue up instead of deadlocking;
3. validate every outflow against what is actually available, and reject it with
   409 INSUFFICIENT_STOCK otherwise (negative stock is never allowed, assumption A9);
4. append immutable ledger rows carrying the balance after each movement;
5. re-evaluate stock alerts for the touched rows, in the same transaction.

Lock order across the codebase: document row (PO, production order) first, then its child
rows, then balances in one sorted batch. Callers commit.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.dbtypes import DataSource, q4
from app.core.errors import AppError, not_found
from app.inventory.models import (
    INBOUND_TYPES,
    InventoryBalance,
    Item,
    ReasonCode,
    StockPolicy,
    StockTransaction,
    TxnType,
    Uom,
    Warehouse,
)

Pair = tuple[uuid.UUID, uuid.UUID]  # (item_id, warehouse_id)
ZERO = Decimal(0)
_FUTURE_SLACK = timedelta(minutes=5)  # clock skew allowed for occurred_at


@dataclass
class Movement:
    item_id: uuid.UUID
    warehouse_id: uuid.UUID
    txn_type: TxnType
    quantity: Decimal  # > 0, base unit
    occurred_at: datetime | None = None
    unit_cost: Decimal | None = None
    reference_type: str | None = None
    reference_id: uuid.UUID | None = None
    reason_code: ReasonCode | None = None
    notes: str | None = None
    transfer_group_id: uuid.UUID | None = None
    reversal_of_id: uuid.UUID | None = None
    # For outflows that consume a production order's reservation: how much of `quantity`
    # comes out of reserved stock (the caller has locked and updated the reservation row).
    from_reserved: Decimal = ZERO
    data_source: DataSource = DataSource.MANUAL

    @property
    def inbound(self) -> bool:
        return self.txn_type in INBOUND_TYPES


@dataclass
class ItemInfo:
    item: Item
    uom_code: str


@dataclass
class PostResult:
    transactions: list[StockTransaction]
    balances: dict[Pair, InventoryBalance]
    items: dict[uuid.UUID, ItemInfo] = field(default_factory=dict)
    warehouses: dict[uuid.UUID, Warehouse] = field(default_factory=dict)


# ── Lookups ───────────────────────────────────────────────────────────────────


async def load_items(
    db: AsyncSession, org_id: uuid.UUID, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, ItemInfo]:
    ids = set(ids)
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Item, Uom.code)
            .join(Uom, Uom.id == Item.base_uom_id)
            .where(Item.org_id == org_id, Item.id.in_(ids))
        )
    ).all()
    return {item.id: ItemInfo(item, code) for item, code in rows}


async def load_warehouses(
    db: AsyncSession, org_id: uuid.UUID, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Warehouse]:
    ids = set(ids)
    if not ids:
        return {}
    stmt = select(Warehouse).where(Warehouse.org_id == org_id, Warehouse.id.in_(ids))
    return {w.id: w for w in (await db.execute(stmt)).scalars()}


async def lock_balances(
    db: AsyncSession, org_id: uuid.UUID, pairs: Iterable[Pair]
) -> dict[Pair, InventoryBalance]:
    """Create missing balance rows, then lock all of them in (item, warehouse) order."""
    ordered = sorted(set(pairs))
    if not ordered:
        return {}
    await db.execute(
        insert(InventoryBalance)
        .values([{"org_id": org_id, "item_id": i, "warehouse_id": w} for i, w in ordered])
        .on_conflict_do_nothing()
    )
    rows = (
        await db.execute(
            select(InventoryBalance)
            .where(
                InventoryBalance.org_id == org_id,
                tuple_(InventoryBalance.item_id, InventoryBalance.warehouse_id).in_(ordered),
            )
            .order_by(InventoryBalance.item_id, InventoryBalance.warehouse_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars()
    return {(b.item_id, b.warehouse_id): b for b in rows}


# ── Posting ───────────────────────────────────────────────────────────────────


def _fmt(q: Decimal) -> str:
    return f"{q:.4f}"


def insufficient_stock(
    info: ItemInfo, wh: Warehouse, requested: Decimal, available: Decimal
) -> AppError:
    available = max(available, ZERO)
    return AppError(
        409,
        "INSUFFICIENT_STOCK",
        f"Cannot take {_fmt(requested)} {info.uom_code} of {info.item.sku} from {wh.code}: "
        f"{_fmt(available)} {info.uom_code} available.",
        {
            "item_id": str(info.item.id),
            "warehouse_id": str(wh.id),
            "available": _fmt(available),
            "requested": _fmt(requested),
        },
    )


async def post_movements(
    db: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    movements: Sequence[Movement],
    *,
    evaluate_alerts: bool = True,
    allow_inactive: bool = False,
) -> PostResult:
    if not movements:
        raise AppError(400, "VALIDATION_ERROR", "Nothing to post.")
    now = clock.now()
    items = await load_items(db, org_id, (m.item_id for m in movements))
    warehouses = await load_warehouses(db, org_id, (m.warehouse_id for m in movements))
    for m in movements:
        if m.item_id not in items:
            raise not_found("Item")
        if m.warehouse_id not in warehouses:
            raise not_found("Warehouse")
        if m.quantity <= 0:
            raise AppError(400, "VALIDATION_ERROR", "Quantities must be greater than zero.")
        if m.occurred_at and m.occurred_at > now + _FUTURE_SLACK:
            raise AppError(400, "VALIDATION_ERROR", "occurred_at cannot be in the future.")
        if m.inbound and not allow_inactive:
            if not items[m.item_id].item.is_active:
                raise AppError(409, "ITEM_INACTIVE", f"{items[m.item_id].item.sku} is inactive.")
            if not warehouses[m.warehouse_id].is_active:
                raise AppError(
                    409, "WAREHOUSE_INACTIVE", f"{warehouses[m.warehouse_id].code} is inactive."
                )

    balances = await lock_balances(db, org_id, ((m.item_id, m.warehouse_id) for m in movements))

    txns: list[StockTransaction] = []
    for m in movements:
        bal = balances[(m.item_id, m.warehouse_id)]
        qty = q4(m.quantity)
        if m.inbound:
            bal.on_hand = q4(bal.on_hand + qty)
        else:
            from_reserved = q4(m.from_reserved)
            if from_reserved < 0 or from_reserved > qty or from_reserved > bal.reserved:
                raise AppError(500, "INTERNAL_ERROR", "Reservation accounting mismatch.")
            free = bal.on_hand - bal.reserved
            if qty - from_reserved > free:
                raise insufficient_stock(
                    items[m.item_id], warehouses[m.warehouse_id], qty, free + from_reserved
                )
            bal.on_hand = q4(bal.on_hand - qty)
            bal.reserved = q4(bal.reserved - from_reserved)
        bal.version += 1
        bal.updated_at = now
        txn = StockTransaction(
            id=uuid.uuid4(),
            org_id=org_id,
            item_id=m.item_id,
            warehouse_id=m.warehouse_id,
            txn_type=m.txn_type,
            direction=1 if m.inbound else -1,
            quantity=qty,
            balance_after=bal.on_hand,
            unit_cost=(
                q4(m.unit_cost) if m.unit_cost is not None else items[m.item_id].item.standard_cost
            ),
            reference_type=m.reference_type,
            reference_id=m.reference_id,
            transfer_group_id=m.transfer_group_id,
            reversal_of_id=m.reversal_of_id,
            reason_code=m.reason_code,
            notes=m.notes,
            data_source=m.data_source,
            occurred_at=m.occurred_at or now,
            posted_at=now,
            created_by=user_id,
        )
        db.add(txn)
        txns.append(txn)
    await db.flush()

    if evaluate_alerts:
        from app.alerts.service import evaluate_stock_alerts

        await evaluate_stock_alerts(
            db,
            org_id,
            balances,
            items,
            warehouses,
            trigger={"type": "stock_transaction", "id": str(txns[-1].id)},
        )
    return PostResult(txns, balances, items, warehouses)


# ── Reservations (production orders) ─────────────────────────────────────────


async def reserve_available(
    db: AsyncSession, org_id: uuid.UUID, wanted: dict[Pair, Decimal]
) -> dict[Pair, Decimal]:
    """Reserve up to `wanted` of each (item, warehouse) from unreserved stock.
    Returns what was actually reserved (never more than is free)."""
    balances = await lock_balances(db, org_id, wanted.keys())
    reserved: dict[Pair, Decimal] = {}
    for pair, qty in wanted.items():
        bal = balances[pair]
        take = q4(max(ZERO, min(qty, bal.on_hand - bal.reserved)))
        if take > 0:
            bal.reserved = q4(bal.reserved + take)
            bal.version += 1
        reserved[pair] = take
    await db.flush()
    return reserved


async def release_reservation(
    db: AsyncSession, org_id: uuid.UUID, release: dict[Pair, Decimal]
) -> None:
    release = {p: q for p, q in release.items() if q > 0}
    if not release:
        return
    balances = await lock_balances(db, org_id, release.keys())
    for pair, qty in release.items():
        bal = balances[pair]
        bal.reserved = q4(max(ZERO, bal.reserved - qty))
        bal.version += 1
    await db.flush()


# ── Policies ──────────────────────────────────────────────────────────────────


async def load_policies(
    db: AsyncSession, org_id: uuid.UUID, pairs: Iterable[Pair]
) -> dict[Pair, StockPolicy]:
    pairs = list(set(pairs))
    if not pairs:
        return {}
    stmt = select(StockPolicy).where(
        StockPolicy.org_id == org_id,
        tuple_(StockPolicy.item_id, StockPolicy.warehouse_id).in_(pairs),
    )
    return {(p.item_id, p.warehouse_id): p for p in (await db.execute(stmt)).scalars()}
