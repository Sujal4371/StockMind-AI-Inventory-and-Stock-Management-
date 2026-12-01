"""Production order lifecycle and its stock effects.

    draft ─plan─▶ planned ─release─▶ released ─start/first posting─▶ in_progress ─▶ completed
      └──────────────┴──────────┴──cancel──▶ cancelled

Release freezes the active BOM onto the order as material lines and reserves what free stock
there is for the remaining quantity. Output and consumption postings go through the stock
ledger; reservations are drawn down as components are consumed and released when the order
completes or is cancelled. Lock order: order row, its material rows, then balances (sorted).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.service import evaluate_stock_alerts
from app.core import clock
from app.core.dbtypes import DataSource, q4
from app.core.deps import Principal
from app.core.errors import AppError, not_found
from app.core.permissions import Permission
from app.inventory.ledger import (
    Movement,
    Pair,
    PostResult,
    load_items,
    load_warehouses,
    lock_balances,
    post_movements,
    release_reservation,
    reserve_available,
)
from app.inventory.models import InventoryBalance, TxnType
from app.inventory.views import item_ref, warehouse_ref
from app.platform.audit import record_audit
from app.production.models import (
    Bom,
    BomLine,
    ProductionLine,
    ProductionOrder,
    ProductionOrderMaterial,
    ProductionStatus,
)
from app.production.requirements import (
    ZERO,
    gross_requirement,
    net_requirement,
    per_unit_need,
    shortfall_now,
    still_needed,
)
from app.production.schemas import (
    LineRef,
    MaterialOut,
    ProductionOrderOut,
    RequirementLine,
    RequirementsOut,
)

S = ProductionStatus
RUNNING = (S.RELEASED, S.IN_PROGRESS)
REF_TYPE = "production_order"


def invalid_transition(order: ProductionOrder, action: str) -> AppError:
    return AppError(
        409,
        "INVALID_TRANSITION",
        f"{order.number} is {order.status.value.replace('_', ' ')}; it can't be {action}.",
        {"status": order.status.value, "action": action},
    )


# ── Lookups ──────────────────────────────────────────────────────────────────


async def active_bom(db: AsyncSession, org_id: uuid.UUID, item_id: uuid.UUID) -> Bom | None:
    stmt = select(Bom).where(Bom.org_id == org_id, Bom.item_id == item_id, Bom.is_active.is_(True))
    return (await db.execute(stmt)).scalar_one_or_none()


async def bom_lines(db: AsyncSession, org_id: uuid.UUID, bom_id: uuid.UUID) -> list[BomLine]:
    stmt = (
        select(BomLine)
        .where(BomLine.org_id == org_id, BomLine.bom_id == bom_id)
        .order_by(BomLine.line_no)
    )
    return list((await db.execute(stmt)).scalars())


async def order_materials(
    db: AsyncSession, org_id: uuid.UUID, order_ids: list[uuid.UUID], *, for_update: bool = False
) -> dict[uuid.UUID, list[ProductionOrderMaterial]]:
    out: dict[uuid.UUID, list[ProductionOrderMaterial]] = defaultdict(list)
    if not order_ids:
        return out
    stmt = (
        select(ProductionOrderMaterial)
        .where(
            ProductionOrderMaterial.org_id == org_id,
            ProductionOrderMaterial.production_order_id.in_(order_ids),
        )
        .order_by(ProductionOrderMaterial.production_order_id, ProductionOrderMaterial.item_id)
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    for m in (await db.execute(stmt)).scalars():
        out[m.production_order_id].append(m)
    return out


def allowed_actions(order: ProductionOrder, principal: Principal | None) -> list[str]:
    if principal is None:
        return []
    actions: list[str] = []
    if principal.has(Permission.PRODUCTION_WRITE):
        if order.status == S.DRAFT:
            actions.append("plan")
        if order.status in (S.DRAFT, S.PLANNED):
            actions.append("release")
        if order.status == S.RELEASED:
            actions += ["reserve", "start"]
        if order.status == S.IN_PROGRESS:
            actions.append("reserve")
        if order.status in RUNNING:
            actions.append("complete")
        if order.status in (S.DRAFT, S.PLANNED, S.RELEASED):
            actions.append("cancel")
        if order.status not in (S.COMPLETED, S.CANCELLED):
            actions.append("edit")
    if order.status in RUNNING and (
        principal.has(Permission.STOCK_POST) or principal.has(Permission.STOCK_POST_PRODUCTION)
    ):
        actions += ["output", "consume"]
    return actions


async def orders_out(
    db: AsyncSession,
    org_id: uuid.UUID,
    orders: list[ProductionOrder],
    principal: Principal | None = None,
) -> list[ProductionOrderOut]:
    mats = await order_materials(db, org_id, [o.id for o in orders])
    item_ids = {o.item_id for o in orders} | {m.item_id for ms in mats.values() for m in ms}
    items = await load_items(db, org_id, item_ids)
    whs = await load_warehouses(db, org_id, {o.warehouse_id for o in orders})
    line_ids = {o.line_id for o in orders}
    lines = {
        ln.id: ln
        for ln in (
            await db.execute(
                select(ProductionLine).where(
                    ProductionLine.org_id == org_id, ProductionLine.id.in_(line_ids)
                )
            )
        ).scalars()
    }
    bom_ids = {o.bom_id for o in orders if o.bom_id}
    bom_versions: dict[uuid.UUID, int] = {}
    if bom_ids:
        rows = await db.execute(
            select(Bom.id, Bom.version).where(Bom.org_id == org_id, Bom.id.in_(bom_ids))
        )
        bom_versions = {bid: v for bid, v in rows}
    out = []
    for o in orders:
        line = lines[o.line_id]
        out.append(
            ProductionOrderOut(
                id=o.id,
                number=o.number,
                item=item_ref(items[o.item_id]),
                bom_id=o.bom_id,
                bom_version=bom_versions.get(o.bom_id) if o.bom_id else None,
                line=LineRef(id=line.id, code=line.code, name=line.name),
                warehouse=warehouse_ref(whs[o.warehouse_id]),
                quantity=o.quantity,
                quantity_completed=o.quantity_completed,
                planned_start=o.planned_start,
                planned_end=o.planned_end,
                priority=o.priority,
                status=o.status,
                notes=o.notes,
                released_at=o.released_at,
                started_at=o.started_at,
                completed_at=o.completed_at,
                cancelled_at=o.cancelled_at,
                cancel_reason=o.cancel_reason,
                data_source=o.data_source,
                version=o.version,
                created_at=o.created_at,
                updated_at=o.updated_at,
                materials=[
                    MaterialOut(
                        item=item_ref(items[m.item_id]),
                        qty_per_unit=m.qty_per_unit,
                        gross_qty=m.gross_qty,
                        issued_qty=m.issued_qty,
                        reserved_qty=m.reserved_qty,
                        still_needed=still_needed(m.gross_qty, m.issued_qty),
                    )
                    for m in mats.get(o.id, [])
                ],
                allowed_actions=allowed_actions(o, principal),
            )
        )
    return out


async def order_out(
    db: AsyncSession, org_id: uuid.UUID, order: ProductionOrder, principal: Principal | None = None
) -> ProductionOrderOut:
    await db.flush()
    await db.refresh(order)
    return (await orders_out(db, org_id, [order], principal))[0]


async def _audit(
    db: AsyncSession,
    principal: Principal | None,
    order: ProductionOrder,
    action: str,
    after: dict[str, Any] | None = None,
    *,
    before_status: ProductionStatus | None = None,
) -> None:
    await record_audit(
        db,
        org_id=order.org_id,
        user_id=principal.user_id if principal else None,
        actor_type="user" if principal else "system",
        action=f"production_order.{action}",
        entity_type="production_order",
        entity_id=order.id,
        before={"status": before_status.value} if before_status else None,
        after={"number": order.number, "status": order.status.value, **(after or {})},
    )


async def ensure_line_and_warehouse(
    db: AsyncSession, org_id: uuid.UUID, line_id: uuid.UUID, warehouse_id: uuid.UUID
) -> None:
    line = (
        await db.execute(
            select(ProductionLine).where(
                ProductionLine.org_id == org_id, ProductionLine.id == line_id
            )
        )
    ).scalar_one_or_none()
    if line is None:
        raise not_found("Production line")
    if not line.is_active:
        raise AppError(409, "LINE_INACTIVE", f"Line {line.code} is inactive.")
    wh = (await load_warehouses(db, org_id, [warehouse_id])).get(warehouse_id)
    if wh is None:
        raise not_found("Warehouse")
    if not wh.is_active:
        raise AppError(409, "WAREHOUSE_INACTIVE", f"{wh.code} is inactive.")


async def _reevaluate(
    db: AsyncSession, org_id: uuid.UUID, pairs: list[Pair], order: ProductionOrder
) -> None:
    """Reservations change available stock, so stock alerts are re-checked."""
    if not pairs:
        return
    balances = await lock_balances(db, org_id, pairs)
    await evaluate_stock_alerts(
        db, org_id, balances, {}, {}, trigger={"type": REF_TYPE, "id": str(order.id)}
    )


# ── Transitions ──────────────────────────────────────────────────────────────


async def plan(db: AsyncSession, principal: Principal, order: ProductionOrder) -> None:
    if order.status != S.DRAFT:
        raise invalid_transition(order, "planned")
    order.status = S.PLANNED
    order.version += 1
    await _audit(db, principal, order, "plan", before_status=S.DRAFT)


async def _top_up(
    db: AsyncSession,
    org_id: uuid.UUID,
    order: ProductionOrder,
    mats: list[ProductionOrderMaterial],
) -> dict[str, str]:
    """Reserve free stock up to what each component still needs for the remaining output."""
    remaining = order.quantity - order.quantity_completed
    wanted: dict[Pair, Decimal] = {}
    for m in mats:
        need = gross_requirement(remaining, m.qty_per_unit) - m.reserved_qty
        if need > 0:
            wanted[(m.item_id, m.warehouse_id)] = q4(need)
    if not wanted:
        return {}
    got = await reserve_available(db, org_id, wanted)
    reserved = {}
    for m in mats:
        take = got.get((m.item_id, m.warehouse_id), ZERO)
        if take > 0:
            m.reserved_qty = q4(m.reserved_qty + take)
            reserved[str(m.item_id)] = f"{take:.4f}"
    await _reevaluate(db, org_id, list(wanted), order)
    return reserved


async def release(db: AsyncSession, principal: Principal, order: ProductionOrder) -> None:
    if order.status not in (S.DRAFT, S.PLANNED):
        raise invalid_transition(order, "released")
    org_id = order.org_id
    await ensure_line_and_warehouse(db, org_id, order.line_id, order.warehouse_id)
    bom = await active_bom(db, org_id, order.item_id)
    if bom is None:
        raise AppError(
            409, "NO_ACTIVE_BOM", "This item has no active bill of materials; create one first."
        )
    mats = []
    for ln in await bom_lines(db, org_id, bom.id):
        per = per_unit_need(ln.qty_per_output, bom.output_quantity, ln.scrap_pct)
        mat = ProductionOrderMaterial(
            org_id=org_id,
            production_order_id=order.id,
            item_id=ln.component_item_id,
            warehouse_id=order.warehouse_id,
            qty_per_unit=per,
            gross_qty=gross_requirement(order.quantity, per),
            reserved_qty=ZERO,
            issued_qty=ZERO,
        )
        db.add(mat)
        mats.append(mat)
    await db.flush()
    reserved = await _top_up(db, org_id, order, mats)
    before = order.status
    order.bom_id = bom.id
    order.status = S.RELEASED
    order.released_at = clock.now()
    order.version += 1
    await _audit(
        db,
        principal,
        order,
        "release",
        {"bom_id": str(bom.id), "bom_version": bom.version, "reserved": reserved},
        before_status=before,
    )


async def reserve(db: AsyncSession, principal: Principal, order: ProductionOrder) -> None:
    if order.status not in RUNNING:
        raise invalid_transition(order, "reserved for")
    mats = (await order_materials(db, order.org_id, [order.id], for_update=True))[order.id]
    reserved = await _top_up(db, order.org_id, order, mats)
    order.version += 1
    await _audit(db, principal, order, "reserve", {"reserved": reserved})


def _ensure_running(order: ProductionOrder) -> None:
    if order.status == S.RELEASED:
        order.status = S.IN_PROGRESS
        order.started_at = clock.now()
    elif order.status != S.IN_PROGRESS:
        raise invalid_transition(order, "posted to")


async def start(db: AsyncSession, principal: Principal, order: ProductionOrder) -> None:
    if order.status != S.RELEASED:
        raise invalid_transition(order, "started")
    _ensure_running(order)
    order.version += 1
    await _audit(db, principal, order, "start", before_status=S.RELEASED)


async def _finish(
    db: AsyncSession,
    org_id: uuid.UUID,
    order: ProductionOrder,
    mats: list[ProductionOrderMaterial],
    to: ProductionStatus,
) -> None:
    release = {(m.item_id, m.warehouse_id): m.reserved_qty for m in mats if m.reserved_qty > 0}
    await release_reservation(db, org_id, release)
    for m in mats:
        m.reserved_qty = ZERO
    now = clock.now()
    order.status = to
    if to == S.COMPLETED:
        order.completed_at = now
    else:
        order.cancelled_at = now
    await _reevaluate(db, org_id, list(release), order)


async def complete(
    db: AsyncSession, principal: Principal, order: ProductionOrder, comment: str | None = None
) -> None:
    if order.status not in RUNNING:
        raise invalid_transition(order, "completed")
    before = order.status
    mats = (await order_materials(db, order.org_id, [order.id], for_update=True))[order.id]
    await _finish(db, order.org_id, order, mats, S.COMPLETED)
    order.version += 1
    await _audit(
        db,
        principal,
        order,
        "complete",
        {"quantity_completed": f"{order.quantity_completed:.4f}", "comment": comment},
        before_status=before,
    )


async def cancel(
    db: AsyncSession, principal: Principal, order: ProductionOrder, reason: str | None
) -> None:
    if order.status not in (S.DRAFT, S.PLANNED, S.RELEASED):
        raise invalid_transition(order, "cancelled")
    before = order.status
    mats = (await order_materials(db, order.org_id, [order.id], for_update=True))[order.id]
    await _finish(db, order.org_id, order, mats, S.CANCELLED)
    order.cancel_reason = reason
    order.version += 1
    await _audit(db, principal, order, "cancel", {"reason": reason}, before_status=before)


# ── Stock postings ───────────────────────────────────────────────────────────


def _consumption_movements(
    order: ProductionOrder,
    mats: dict[uuid.UUID, ProductionOrderMaterial],
    quantities: dict[uuid.UUID, Decimal],
    occurred_at: datetime | None,
    notes: str | None,
    data_source: DataSource,
) -> list[Movement]:
    movements = []
    for item_id, qty in quantities.items():
        qty = q4(qty)
        if qty <= 0:
            continue
        mat = mats.get(item_id)
        if mat is None:
            raise AppError(
                409,
                "NOT_IN_BOM",
                f"This component isn't on {order.number}'s bill of materials.",
                {"item_id": str(item_id)},
            )
        from_reserved = min(qty, mat.reserved_qty)
        mat.reserved_qty = q4(mat.reserved_qty - from_reserved)
        mat.issued_qty = q4(mat.issued_qty + qty)
        movements.append(
            Movement(
                item_id,
                order.warehouse_id,
                TxnType.PRODUCTION_CONSUMPTION,
                qty,
                occurred_at=occurred_at,
                reference_type=REF_TYPE,
                reference_id=order.id,
                notes=notes,
                from_reserved=from_reserved,
                data_source=data_source,
            )
        )
    return movements


async def report_output(
    db: AsyncSession,
    principal: Principal | None,
    order: ProductionOrder,
    quantity: Decimal,
    *,
    backflush: bool = True,
    occurred_at: datetime | None = None,
    notes: str | None = None,
    data_source: DataSource = DataSource.MANUAL,
) -> PostResult:
    quantity = q4(quantity)
    _ensure_running(order)
    if order.quantity_completed + quantity > order.quantity:
        left = order.quantity - order.quantity_completed
        raise AppError(
            409,
            "OVER_PRODUCTION",
            f"Only {left:.4f} more can be reported on {order.number}.",
            {"remaining": f"{left:.4f}", "requested": f"{quantity:.4f}"},
        )
    mats_list = (await order_materials(db, order.org_id, [order.id], for_update=True))[order.id]
    mats = {m.item_id: m for m in mats_list}
    movements: list[Movement] = []
    if backflush:
        movements += _consumption_movements(
            order,
            mats,
            {m.item_id: m.qty_per_unit * quantity for m in mats_list},
            occurred_at,
            notes or "Backflush",
            data_source,
        )
    movements.append(
        Movement(
            order.item_id,
            order.warehouse_id,
            TxnType.PRODUCTION_OUTPUT,
            quantity,
            occurred_at=occurred_at,
            reference_type=REF_TYPE,
            reference_id=order.id,
            notes=notes,
            data_source=data_source,
        )
    )
    user_id = principal.user_id if principal else None
    result = await post_movements(db, order.org_id, user_id, movements, allow_inactive=True)
    order.quantity_completed = q4(order.quantity_completed + quantity)
    if order.quantity_completed == order.quantity:
        await _finish(db, order.org_id, order, mats_list, S.COMPLETED)
    order.version += 1
    await _audit(
        db,
        principal,
        order,
        "output",
        {"quantity": f"{quantity:.4f}", "backflush": backflush},
    )
    return result


async def consume(
    db: AsyncSession,
    principal: Principal | None,
    order: ProductionOrder,
    quantities: dict[uuid.UUID, Decimal],
    *,
    occurred_at: datetime | None = None,
    notes: str | None = None,
    data_source: DataSource = DataSource.MANUAL,
) -> PostResult:
    _ensure_running(order)
    mats = {
        m.item_id: m
        for m in (await order_materials(db, order.org_id, [order.id], for_update=True))[order.id]
    }
    movements = _consumption_movements(order, mats, quantities, occurred_at, notes, data_source)
    user_id = principal.user_id if principal else None
    result = await post_movements(db, order.org_id, user_id, movements, allow_inactive=True)
    order.version += 1
    await _audit(
        db,
        principal,
        order,
        "consume",
        {"lines": {str(k): f"{v:.4f}" for k, v in quantities.items()}},
    )
    return result


async def post_production_movement(
    db: AsyncSession,
    principal: Principal,
    *,
    order_id: uuid.UUID,
    consumption: bool,
    item_id: uuid.UUID,
    warehouse_id: uuid.UUID,
    quantity: Decimal,
    occurred_at: datetime | None,
    notes: str | None,
) -> PostResult:
    """A production posting made through POST /inventory/transactions."""
    order = (
        await db.execute(
            select(ProductionOrder)
            .where(ProductionOrder.org_id == principal.org_id, ProductionOrder.id == order_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        raise not_found("Production order")
    if warehouse_id != order.warehouse_id:
        raise AppError(
            409, "WRONG_WAREHOUSE", f"{order.number} draws materials from another warehouse."
        )
    if consumption:
        return await consume(
            db, principal, order, {item_id: quantity}, occurred_at=occurred_at, notes=notes
        )
    if item_id != order.item_id:
        raise AppError(409, "WRONG_ITEM", f"{order.number} produces a different item.")
    return await report_output(
        db, principal, order, quantity, backflush=False, occurred_at=occurred_at, notes=notes
    )


# ── Requirements ─────────────────────────────────────────────────────────────


async def scheduled_receipts(
    db: AsyncSession, org_id: uuid.UUID, item_ids: list[uuid.UUID], until: date
) -> dict[uuid.UUID, Decimal]:
    """Open quantity on approved / ordered / partially received PO lines due by `until`."""
    from app.procurement.models import POStatus, PurchaseOrder, PurchaseOrderLine

    if not item_ids:
        return {}
    line = PurchaseOrderLine
    open_qty = line.qty_ordered - line.qty_accepted - line.qty_cancelled
    rows = await db.execute(
        select(line.item_id, func.sum(open_qty))
        .join(PurchaseOrder, and_(PurchaseOrder.id == line.po_id, PurchaseOrder.org_id == org_id))
        .where(
            line.org_id == org_id,
            line.item_id.in_(item_ids),
            line.expected_date <= until,
            open_qty > 0,
            PurchaseOrder.status.in_(
                [POStatus.APPROVED, POStatus.ORDERED, POStatus.PARTIALLY_RECEIVED]
            ),
        )
        .group_by(line.item_id)
    )
    return {item_id: q4(qty) for item_id, qty in rows}


async def requirements(
    db: AsyncSession, org_id: uuid.UUID, order: ProductionOrder
) -> RequirementsOut:
    notes: list[str] = []
    remaining = order.quantity - order.quantity_completed
    mats = (await order_materials(db, org_id, [order.id]))[order.id]
    bom_version = None
    if mats:
        rows = [
            (m.item_id, m.qty_per_unit, m.gross_qty, m.issued_qty, m.reserved_qty) for m in mats
        ]
        if order.bom_id:
            bom = await db.get(Bom, order.bom_id)
            bom_version = bom.version if bom else None
        bom_id = order.bom_id
    else:
        bom = await active_bom(db, org_id, order.item_id)
        bom_id = bom.id if bom else None
        rows = []
        if bom is None:
            notes.append("No active bill of materials: requirements can't be computed yet.")
        else:
            bom_version = bom.version
            notes.append(
                f"Not released yet: computed from the active BOM (version {bom.version}); "
                "nothing is reserved."
            )
            for ln in await bom_lines(db, org_id, bom.id):
                per = per_unit_need(ln.qty_per_output, bom.output_quantity, ln.scrap_pct)
                rows.append(
                    (ln.component_item_id, per, gross_requirement(order.quantity, per), ZERO, ZERO)
                )

    item_ids = [r[0] for r in rows]
    items = await load_items(db, org_id, item_ids)
    whs = await load_warehouses(db, org_id, [order.warehouse_id])
    balances: dict[uuid.UUID, InventoryBalance] = {}
    if item_ids:
        stmt = select(InventoryBalance).where(
            InventoryBalance.org_id == org_id,
            InventoryBalance.warehouse_id == order.warehouse_id,
            InventoryBalance.item_id.in_(item_ids),
        )
        balances = {b.item_id: b for b in (await db.execute(stmt)).scalars()}
    receipts = await scheduled_receipts(db, org_id, item_ids, order.planned_start)
    if receipts:
        notes.append(
            "Scheduled receipts count open purchase-order lines due by the planned start, in "
            "any warehouse: the receiving warehouse is chosen when goods arrive."
        )
    closed = order.status in (S.COMPLETED, S.CANCELLED)
    lines = []
    for item_id, per, gross, issued, reserved in rows:
        bal = balances.get(item_id)
        on_hand = bal.on_hand if bal else ZERO
        free = (bal.on_hand - bal.reserved) if bal else ZERO
        needed = ZERO if closed else gross_requirement(remaining, per)
        needed = min(needed, still_needed(gross, issued)) if mats else needed
        lines.append(
            RequirementLine(
                item=item_ref(items[item_id]),
                qty_per_unit=per,
                gross_qty=gross,
                issued_qty=issued,
                still_needed=needed,
                reserved_qty=reserved,
                on_hand=on_hand,
                free_stock=max(free, ZERO),
                shortfall_now=shortfall_now(needed, reserved, free),
                scheduled_receipts=receipts.get(item_id, ZERO),
                net_requirement=net_requirement(
                    needed, reserved, free, receipts.get(item_id, ZERO)
                ),
            )
        )
    return RequirementsOut(
        order_id=order.id,
        number=order.number,
        status=order.status,
        bom_id=bom_id,
        bom_version=bom_version,
        warehouse=warehouse_ref(whs[order.warehouse_id]),
        remaining_quantity=ZERO if closed else q4(remaining),
        receipts_counted_until=order.planned_start,
        can_start_now=bool(rows) and all(ln.shortfall_now == 0 for ln in lines),
        fully_covered=bool(rows) and all(ln.net_requirement == 0 for ln in lines),
        lines=lines,
        notes=notes,
    )
