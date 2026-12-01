"""Stock: policies, balances, the movement ledger (post, list, reverse) and the dashboard."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.service import evaluate_stock_alerts
from app.core import idempotency
from app.core.crud import get_owned, run_with_retry
from app.core.dbtypes import m2
from app.core.deps import PageParams, Principal, get_principal, require_permission
from app.core.errors import AppError, not_found
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse, Page
from app.database import get_db
from app.inventory.ledger import (
    ItemInfo,
    Movement,
    PostResult,
    load_items,
    load_policies,
    load_warehouses,
    lock_balances,
    post_movements,
)
from app.inventory.models import (
    InventoryBalance,
    Item,
    ItemType,
    ReasonCode,
    StockPolicy,
    StockTransaction,
    TxnType,
    Uom,
    Warehouse,
)
from app.inventory.router import to_base_quantity
from app.inventory.schemas import (
    BalanceOut,
    BalanceStatus,
    InventoryDashboard,
    MovementIn,
    MovementType,
    PolicyIn,
    PolicyOut,
    PostingOut,
    ReverseIn,
    TransactionOut,
)
from app.inventory.status import status_sql
from app.inventory.views import balance_brief, balance_out, txn_out, warehouse_ref
from app.platform.audit import record_audit

router = APIRouter(prefix="/inventory", tags=["Inventory: stock"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)
}
_stock_read = require_permission(Permission.STOCK_READ)

# Permission needed per movement type (Phase 1 §2.3). Any one of the listed ones is enough.
_TYPE_PERMISSIONS: dict[MovementType, tuple[Permission, ...]] = {
    MovementType.ISSUE: (Permission.STOCK_POST,),
    MovementType.TRANSFER: (Permission.STOCK_POST,),
    MovementType.ADJUSTMENT_IN: (Permission.STOCK_ADJUST,),
    MovementType.ADJUSTMENT_OUT: (Permission.STOCK_ADJUST,),
    MovementType.SCRAP: (Permission.STOCK_ADJUST,),
    MovementType.OPENING_BALANCE: (Permission.STOCK_ADJUST,),
    MovementType.PRODUCTION_CONSUMPTION: (Permission.STOCK_POST, Permission.STOCK_POST_PRODUCTION),
    MovementType.PRODUCTION_OUTPUT: (Permission.STOCK_POST, Permission.STOCK_POST_PRODUCTION),
}
_SIMPLE_TYPES = {
    MovementType.ISSUE: TxnType.ISSUE,
    MovementType.ADJUSTMENT_IN: TxnType.ADJUSTMENT_IN,
    MovementType.ADJUSTMENT_OUT: TxnType.ADJUSTMENT_OUT,
    MovementType.SCRAP: TxnType.SCRAP,
    MovementType.OPENING_BALANCE: TxnType.OPENING_BALANCE,
}
_NOT_REVERSIBLE = {
    TxnType.PURCHASE_RECEIPT: "Goods receipts can't be reversed here; they belong to the PO.",
    TxnType.PRODUCTION_CONSUMPTION: "Production postings belong to the production order.",
    TxnType.PRODUCTION_OUTPUT: "Production postings belong to the production order.",
}


def require_any(principal: Principal, perms: tuple[Permission, ...]) -> None:
    if not any(principal.has(p) for p in perms):
        raise AppError(
            403,
            "INSUFFICIENT_PERMISSIONS",
            "You do not have permission to perform this action.",
            {"required": [perms[-1].value]},
        )


async def posting_response(
    db: AsyncSession, org_id: uuid.UUID, result: PostResult
) -> dict[str, Any]:
    policies = await load_policies(db, org_id, result.balances.keys())
    body = PostingOut(
        transactions=[txn_out(t, result.items, result.warehouses) for t in result.transactions],
        balances=[balance_brief(b, policies.get(p)) for p, b in sorted(result.balances.items())],
    )
    return body.model_dump(mode="json")


def _policy_out(p: StockPolicy, wh: Warehouse) -> PolicyOut:
    return PolicyOut(
        item_id=p.item_id,
        warehouse=warehouse_ref(wh),
        reorder_level=p.reorder_level,
        safety_stock=p.safety_stock,
        max_stock=p.max_stock,
        reorder_qty=p.reorder_qty,
        updated_at=p.updated_at,
    )


# ── Policies ─────────────────────────────────────────────────────────────────


@router.get(
    "/policies", response_model=list[PolicyOut], responses=_ERRORS, summary="Stock policies"
)
async def list_policies(
    item_id: uuid.UUID | None = None,
    warehouse_id: uuid.UUID | None = None,
    principal: Principal = Depends(_stock_read),
    db: AsyncSession = Depends(get_db),
) -> list[PolicyOut]:
    conditions = [StockPolicy.org_id == principal.org_id]
    if item_id:
        conditions.append(StockPolicy.item_id == item_id)
    if warehouse_id:
        conditions.append(StockPolicy.warehouse_id == warehouse_id)
    rows = (
        await db.execute(
            select(StockPolicy, Warehouse)
            .join(
                Warehouse,
                and_(
                    Warehouse.id == StockPolicy.warehouse_id,
                    Warehouse.org_id == principal.org_id,
                ),
            )
            .where(*conditions)
            .order_by(StockPolicy.item_id, Warehouse.code)
            .limit(1000)
        )
    ).all()
    return [_policy_out(p, w) for p, w in rows]


def _fmt_levels(values: dict[str, Any]) -> dict[str, str | None]:
    return {k: (f"{v:.4f}" if v is not None else None) for k, v in values.items()}


async def set_policy(
    db: AsyncSession, principal: Principal, data: PolicyIn, *, audit: bool = True
) -> StockPolicy:
    """Upsert a policy and re-evaluate stock alerts for that item and warehouse."""
    org_id = principal.org_id
    infos = await load_items(db, org_id, [data.item_id])
    whs = await load_warehouses(db, org_id, [data.warehouse_id])
    if data.item_id not in infos:
        raise not_found("Item")
    if data.warehouse_id not in whs:
        raise not_found("Warehouse")
    balances = await lock_balances(db, org_id, [(data.item_id, data.warehouse_id)])
    values = {
        "reorder_level": data.reorder_level,
        "safety_stock": data.safety_stock,
        "max_stock": data.max_stock,
        "reorder_qty": data.reorder_qty,
    }
    before = await db.get(StockPolicy, (org_id, data.item_id, data.warehouse_id))
    before_snapshot = _fmt_levels({k: getattr(before, k) for k in values}) if before else None
    await db.execute(
        insert(StockPolicy)
        .values(org_id=org_id, item_id=data.item_id, warehouse_id=data.warehouse_id, **values)
        .on_conflict_do_update(
            index_elements=[StockPolicy.org_id, StockPolicy.item_id, StockPolicy.warehouse_id],
            set_={**values, "updated_at": func.now()},
        )
    )
    policy = (
        await db.execute(
            select(StockPolicy)
            .where(
                StockPolicy.org_id == org_id,
                StockPolicy.item_id == data.item_id,
                StockPolicy.warehouse_id == data.warehouse_id,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    await evaluate_stock_alerts(
        db,
        org_id,
        balances,
        infos,
        whs,
        trigger={"type": "stock_policy", "id": f"{data.item_id}:{data.warehouse_id}"},
    )
    if audit:
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="stock_policy.set",
            entity_type="item",
            entity_id=data.item_id,
            before=before_snapshot,
            after={"warehouse": whs[data.warehouse_id].code, **_fmt_levels(values)},
        )
    return policy


@router.put(
    "/policies",
    response_model=PolicyOut,
    responses=_ERRORS,
    summary="Set reorder level, safety stock and limits for an item in a warehouse",
)
async def put_policy(
    data: PolicyIn,
    principal: Principal = Depends(require_permission(Permission.ITEMS_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> PolicyOut:
    policy = await set_policy(db, principal, data)
    wh = (await load_warehouses(db, principal.org_id, [data.warehouse_id]))[data.warehouse_id]
    out = _policy_out(policy, wh)
    await db.commit()
    return out


# ── Balances ─────────────────────────────────────────────────────────────────


def balance_query(org_id: uuid.UUID) -> tuple[Any, Any]:
    status_expr = status_sql(
        InventoryBalance.on_hand,
        InventoryBalance.reserved,
        StockPolicy.reorder_level,
        StockPolicy.safety_stock,
    )
    stmt = (
        select(InventoryBalance, Item, Uom.code, Warehouse, StockPolicy)
        .join(Item, and_(Item.id == InventoryBalance.item_id, Item.org_id == org_id))
        .join(Uom, Uom.id == Item.base_uom_id)
        .join(
            Warehouse,
            and_(Warehouse.id == InventoryBalance.warehouse_id, Warehouse.org_id == org_id),
        )
        .outerjoin(
            StockPolicy,
            and_(
                StockPolicy.org_id == org_id,
                StockPolicy.item_id == InventoryBalance.item_id,
                StockPolicy.warehouse_id == InventoryBalance.warehouse_id,
            ),
        )
        .where(InventoryBalance.org_id == org_id)
    )
    return stmt, status_expr


@router.get(
    "/balances", response_model=Page[BalanceOut], responses=_ERRORS, summary="Stock balances"
)
async def list_balances(
    page: PageParams = Depends(),
    q: str | None = Query(None, max_length=100, description="Search SKU or name"),
    item_id: uuid.UUID | None = None,
    warehouse_id: uuid.UUID | None = None,
    item_type: list[ItemType] | None = Query(None),
    status_filter: list[BalanceStatus] | None = Query(None, alias="status"),
    include_inactive: bool = False,
    principal: Principal = Depends(_stock_read),
    db: AsyncSession = Depends(get_db),
) -> Page[BalanceOut]:
    stmt, status_expr = balance_query(principal.org_id)
    if q:
        pattern = f"%{q.strip().lower()}%"
        stmt = stmt.where(
            or_(func.lower(Item.sku).like(pattern), func.lower(Item.name).like(pattern))
        )
    if item_id:
        stmt = stmt.where(InventoryBalance.item_id == item_id)
    if warehouse_id:
        stmt = stmt.where(InventoryBalance.warehouse_id == warehouse_id)
    if item_type:
        stmt = stmt.where(Item.item_type.in_(item_type))
    if status_filter:
        stmt = stmt.where(status_expr.in_([s.value for s in status_filter]))
    if not include_inactive:
        stmt = stmt.where(Item.is_active.is_(True))
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        await db.execute(
            stmt.order_by(Item.sku, Warehouse.code).offset(page.offset).limit(page.page_size)
        )
    ).all()
    return Page.build(
        [balance_out(b, ItemInfo(i, code), w, p) for b, i, code, w, p in rows], total, page
    )


# ── Movements ────────────────────────────────────────────────────────────────


async def _ensure_no_history(
    db: AsyncSession, org_id: uuid.UUID, item_id: uuid.UUID, warehouse_id: uuid.UUID
) -> None:
    has = (
        await db.execute(
            select(
                exists().where(
                    StockTransaction.org_id == org_id,
                    StockTransaction.item_id == item_id,
                    StockTransaction.warehouse_id == warehouse_id,
                )
            )
        )
    ).scalar_one()
    if has:
        raise AppError(
            409,
            "OPENING_BALANCE_EXISTS",
            "This item already has stock history in this warehouse; use an adjustment instead.",
        )


def _movements_for(data: MovementIn, qty: Any) -> list[Movement]:
    ref_type = data.reference.type if data.reference else None
    ref_id = data.reference.id if data.reference else None
    common = {
        "occurred_at": data.occurred_at,
        "reference_type": ref_type,
        "reference_id": ref_id,
        "notes": data.notes,
    }
    if data.type == MovementType.TRANSFER:
        assert data.to_warehouse_id
        group = uuid.uuid4()
        return [
            Movement(
                data.item_id, data.warehouse_id, TxnType.TRANSFER_OUT, qty,
                transfer_group_id=group, **common,
            ),
            Movement(
                data.item_id, data.to_warehouse_id, TxnType.TRANSFER_IN, qty,
                transfer_group_id=group, **common,
            ),
        ]  # fmt: skip
    return [
        Movement(
            data.item_id,
            data.warehouse_id,
            _SIMPLE_TYPES[data.type],
            qty,
            reason_code=data.reason_code,
            **common,
        )
    ]


@router.post(
    "/transactions",
    response_model=PostingOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Record a stock movement (requires Idempotency-Key)",
)
async def post_transaction(
    data: MovementIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
) -> Any:
    require_any(principal, _TYPE_PERMISSIONS[data.type])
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
        infos = await load_items(db, org_id, [data.item_id])
        if data.item_id not in infos:
            raise not_found("Item")
        qty = await to_base_quantity(db, org_id, infos[data.item_id], data.quantity, data.uom_id)

        if data.type in (MovementType.PRODUCTION_CONSUMPTION, MovementType.PRODUCTION_OUTPUT):
            from app.production.service import post_production_movement

            assert data.reference and data.reference.id
            result = await post_production_movement(
                db,
                principal,
                order_id=data.reference.id,
                consumption=data.type == MovementType.PRODUCTION_CONSUMPTION,
                item_id=data.item_id,
                warehouse_id=data.warehouse_id,
                quantity=qty,
                occurred_at=data.occurred_at,
                notes=data.notes,
            )
        else:
            if data.type == MovementType.OPENING_BALANCE:
                await _ensure_no_history(db, org_id, data.item_id, data.warehouse_id)
            result = await post_movements(db, org_id, principal.user_id, _movements_for(data, qty))
            await record_audit(
                db,
                org_id=org_id,
                user_id=principal.user_id,
                action=f"stock.{data.type.value}",
                entity_type="stock_transaction",
                entity_id=result.transactions[0].id,
                after={
                    "item": infos[data.item_id].item.sku,
                    "quantity": f"{qty:.4f}",
                    "warehouse_id": str(data.warehouse_id),
                    "to_warehouse_id": str(data.to_warehouse_id) if data.to_warehouse_id else None,
                    "reason_code": data.reason_code.value if data.reason_code else None,
                },
            )

        body = await posting_response(db, org_id, result)
        await idempotency.store_response(
            db, claim, org_id=org_id, user_id=principal.user_id, status_code=201, body=body
        )
        await db.commit()
        return JSONResponse(body, status_code=201)

    return await run_with_retry(db, work)


async def txn_page_out(
    db: AsyncSession, org_id: uuid.UUID, txns: list[StockTransaction]
) -> list[TransactionOut]:
    items = await load_items(db, org_id, {t.item_id for t in txns})
    whs = await load_warehouses(db, org_id, {t.warehouse_id for t in txns})
    reversed_by: dict[uuid.UUID, uuid.UUID] = {}
    if txns:
        rows = await db.execute(
            select(StockTransaction.reversal_of_id, StockTransaction.id).where(
                StockTransaction.org_id == org_id,
                StockTransaction.reversal_of_id.in_([t.id for t in txns]),
            )
        )
        reversed_by = {orig: rev for orig, rev in rows}
    return [txn_out(t, items, whs, reversed_by.get(t.id)) for t in txns]


def txn_conditions(
    org_id: uuid.UUID,
    item_id: uuid.UUID | None = None,
    warehouse_id: uuid.UUID | None = None,
    txn_type: list[TxnType] | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    reference_type: str | None = None,
    reference_id: uuid.UUID | None = None,
) -> list[Any]:
    conditions: list[Any] = [StockTransaction.org_id == org_id]
    if item_id:
        conditions.append(StockTransaction.item_id == item_id)
    if warehouse_id:
        conditions.append(StockTransaction.warehouse_id == warehouse_id)
    if txn_type:
        conditions.append(StockTransaction.txn_type.in_(txn_type))
    if occurred_from:
        conditions.append(StockTransaction.occurred_at >= occurred_from)
    if occurred_to:
        conditions.append(StockTransaction.occurred_at < occurred_to)
    if reference_type:
        conditions.append(StockTransaction.reference_type == reference_type)
    if reference_id:
        conditions.append(StockTransaction.reference_id == reference_id)
    return conditions


@router.get(
    "/transactions",
    response_model=Page[TransactionOut],
    responses=_ERRORS,
    summary="Movement history",
)
async def list_transactions(
    page: PageParams = Depends(),
    item_id: uuid.UUID | None = None,
    warehouse_id: uuid.UUID | None = None,
    txn_type: list[TxnType] | None = Query(None),
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    reference_type: str | None = Query(None, max_length=32),
    reference_id: uuid.UUID | None = None,
    sort: Literal["-occurred_at", "occurred_at"] = "-occurred_at",
    principal: Principal = Depends(_stock_read),
    db: AsyncSession = Depends(get_db),
) -> Page[TransactionOut]:
    conditions = txn_conditions(
        principal.org_id, item_id, warehouse_id, txn_type, occurred_from, occurred_to,
        reference_type, reference_id,
    )  # fmt: skip
    total = (
        await db.execute(select(func.count()).select_from(StockTransaction).where(*conditions))
    ).scalar_one()
    t = StockTransaction
    order = (
        (t.occurred_at.desc(), t.posted_at.desc(), t.id)
        if sort == "-occurred_at"
        else (t.occurred_at, t.posted_at, t.id)
    )
    txns = list(
        (
            await db.execute(
                select(t)
                .where(*conditions)
                .order_by(*order)
                .offset(page.offset)
                .limit(page.page_size)
            )
        ).scalars()
    )
    return Page.build(await txn_page_out(db, principal.org_id, txns), total, page)


@router.get(
    "/transactions/{txn_id}",
    response_model=TransactionOut,
    responses=_ERRORS,
    summary="One movement",
)
async def get_transaction(
    txn_id: uuid.UUID,
    principal: Principal = Depends(_stock_read),
    db: AsyncSession = Depends(get_db),
) -> TransactionOut:
    txn = await get_owned(db, StockTransaction, principal.org_id, txn_id, "Stock transaction")
    return (await txn_page_out(db, principal.org_id, [txn]))[0]


@router.post(
    "/transactions/{txn_id}/reverse",
    response_model=PostingOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Post a reversing entry (the ledger itself never changes)",
)
async def reverse_transaction(
    txn_id: uuid.UUID,
    request: Request,
    data: ReverseIn | None = None,
    principal: Principal = Depends(require_permission(Permission.STOCK_ADJUST)),
    db: AsyncSession = Depends(get_db),
) -> Any:
    org_id = principal.org_id
    notes = (data.notes if data else None) or None

    async def work() -> Any:
        claim = await idempotency.claim(
            db,
            request,
            org_id=org_id,
            user_id=principal.user_id,
            body={"txn_id": str(txn_id), "notes": notes},
        )
        if claim and claim.replay:
            return claim.replay
        txn = await get_owned(db, StockTransaction, org_id, txn_id, "Stock transaction")
        if txn.txn_type in _NOT_REVERSIBLE:
            raise AppError(409, "NOT_REVERSIBLE", _NOT_REVERSIBLE[txn.txn_type])
        if txn.reversal_of_id is not None:
            raise AppError(409, "NOT_REVERSIBLE", "A reversing entry can't itself be reversed.")
        originals = [txn]
        if txn.transfer_group_id:
            originals = list(
                (
                    await db.execute(
                        select(StockTransaction)
                        .where(
                            StockTransaction.org_id == org_id,
                            StockTransaction.transfer_group_id == txn.transfer_group_id,
                        )
                        .order_by(StockTransaction.direction)
                    )
                ).scalars()
            )
        already = (
            await db.execute(
                select(
                    exists().where(
                        StockTransaction.org_id == org_id,
                        StockTransaction.reversal_of_id.in_([o.id for o in originals]),
                    )
                )
            )
        ).scalar_one()
        if already:
            raise AppError(409, "ALREADY_REVERSED", "This movement has already been reversed.")

        group = uuid.uuid4() if txn.transfer_group_id else None
        movements = []
        for o in originals:
            if group:  # transfer: move it back
                rtype = TxnType.TRANSFER_IN if o.direction < 0 else TxnType.TRANSFER_OUT
            else:
                rtype = TxnType.ADJUSTMENT_IN if o.direction < 0 else TxnType.ADJUSTMENT_OUT
            movements.append(
                Movement(
                    o.item_id,
                    o.warehouse_id,
                    rtype,
                    o.quantity,
                    unit_cost=o.unit_cost,
                    reason_code=ReasonCode.REVERSAL,
                    reversal_of_id=o.id,
                    transfer_group_id=group,
                    reference_type=o.reference_type,
                    reference_id=o.reference_id,
                    notes=notes or f"Reversal of {o.txn_type.value}",
                )
            )
        # Outflows first, so a transfer reversal fails cleanly if the stock has moved on.
        movements.sort(key=lambda m: m.inbound)
        result = await post_movements(db, org_id, principal.user_id, movements, allow_inactive=True)
        await record_audit(
            db,
            org_id=org_id,
            user_id=principal.user_id,
            action="stock.reverse",
            entity_type="stock_transaction",
            entity_id=txn.id,
            after={"reversed_by": [str(t.id) for t in result.transactions]},
        )
        body = await posting_response(db, org_id, result)
        await idempotency.store_response(
            db, claim, org_id=org_id, user_id=principal.user_id, status_code=201, body=body
        )
        await db.commit()
        return JSONResponse(body, status_code=201)

    return await run_with_retry(db, work)


# ── Dashboard ────────────────────────────────────────────────────────────────


@router.get(
    "/dashboard", response_model=InventoryDashboard, responses=_ERRORS, summary="Inventory KPIs"
)
async def inventory_dashboard(
    principal: Principal = Depends(_stock_read), db: AsyncSession = Depends(get_db)
) -> InventoryDashboard:
    org_id = principal.org_id
    sku_count = (
        await db.execute(
            select(func.count())
            .select_from(Item)
            .where(Item.org_id == org_id, Item.is_active.is_(True))
        )
    ).scalar_one()
    warehouse_count = (
        await db.execute(
            select(func.count())
            .select_from(Warehouse)
            .where(Warehouse.org_id == org_id, Warehouse.is_active.is_(True))
        )
    ).scalar_one()
    stmt, status_expr = balance_query(org_id)
    sub = (
        stmt.where(Item.is_active.is_(True))
        .with_only_columns(
            InventoryBalance.on_hand.label("on_hand"),
            Item.standard_cost.label("cost"),
            status_expr.label("status"),
        )
        .subquery()
    )
    value, low, below, out = (
        await db.execute(
            select(
                func.coalesce(func.sum(sub.c.on_hand * sub.c.cost), 0),
                func.count().filter(sub.c.status == BalanceStatus.LOW.value),
                func.count().filter(sub.c.status == BalanceStatus.BELOW_SAFETY.value),
                func.count().filter(sub.c.status == BalanceStatus.OUT.value),
            )
        )
    ).one()
    recent = list(
        (
            await db.execute(
                select(StockTransaction)
                .where(StockTransaction.org_id == org_id)
                .order_by(StockTransaction.posted_at.desc(), StockTransaction.id)
                .limit(10)
            )
        ).scalars()
    )
    return InventoryDashboard(
        sku_count=sku_count,
        warehouse_count=warehouse_count,
        stock_value=m2(value),
        low_stock_count=low,
        below_safety_count=below,
        out_of_stock_count=out,
        recent_movements=await txn_page_out(db, org_id, recent),
    )
