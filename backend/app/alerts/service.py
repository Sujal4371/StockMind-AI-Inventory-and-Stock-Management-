"""Alert rules. Each rule is a plain condition over stored values; the alert keeps those
values (evidence) and a pointer to what triggered it (AN-01).

Stock rules run inside the posting transaction, while the balance rows are locked, so two
postings can't race to open the same alert. The PO-overdue rule depends on the calendar, so
it runs from a periodic worker job too, and after receipts, cancellations and date changes.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.models import Alert, AlertRule, AlertSeverity, AlertStatus
from app.core import clock
from app.inventory.status import is_below_safety, is_low

if TYPE_CHECKING:
    from app.inventory.ledger import ItemInfo, Pair
    from app.inventory.models import InventoryBalance, Warehouse

STOCK_RULES = (AlertRule.LOW_STOCK, AlertRule.BELOW_SAFETY)


def _q(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.4f}"


async def _unresolved(db: AsyncSession, org_id: uuid.UUID, keys: list[str]) -> dict[str, Alert]:
    if not keys:
        return {}
    stmt = (
        select(Alert)
        .where(
            Alert.org_id == org_id,
            Alert.dedupe_key.in_(keys),
            Alert.status != AlertStatus.RESOLVED,
        )
        .with_for_update()
    )
    return {a.dedupe_key: a for a in (await db.execute(stmt)).scalars()}


def _raise_or_update(
    db: AsyncSession,
    existing: dict[str, Alert],
    *,
    org_id: uuid.UUID,
    key: str,
    rule: AlertRule,
    severity: AlertSeverity,
    title: str,
    evidence: dict[str, Any],
    item_id: uuid.UUID | None = None,
    warehouse_id: uuid.UUID | None = None,
    ref_type: str | None = None,
    ref_id: uuid.UUID | None = None,
) -> None:
    alert = existing.get(key)
    if alert is None:
        db.add(
            Alert(
                org_id=org_id,
                rule=rule,
                severity=severity,
                dedupe_key=key,
                title=title,
                item_id=item_id,
                warehouse_id=warehouse_id,
                ref_type=ref_type,
                ref_id=ref_id,
                evidence=evidence,
                created_at=clock.now(),
                updated_at=clock.now(),
            )
        )
    else:  # keep the status (acknowledged stays acknowledged), refresh the evidence
        alert.title = title
        alert.severity = severity
        alert.evidence = evidence
        alert.updated_at = clock.now()


def _resolve(existing: dict[str, Alert], key: str) -> bool:
    alert = existing.get(key)
    if alert is None:
        return False
    now = clock.now()
    alert.status = AlertStatus.RESOLVED
    alert.resolved_at = now
    alert.updated_at = now
    return True


async def evaluate_stock_alerts(
    db: AsyncSession,
    org_id: uuid.UUID,
    balances: dict[Pair, InventoryBalance],
    items: dict[uuid.UUID, ItemInfo],
    warehouses: dict[uuid.UUID, Warehouse],
    *,
    trigger: dict[str, str],
) -> None:
    """LOW_STOCK and BELOW_SAFETY for the given (locked) balances."""
    from app.inventory.ledger import load_items, load_policies, load_warehouses

    pairs = list(balances)
    policies = await load_policies(db, org_id, pairs)
    missing_items = {i for i, _ in pairs} - set(items)
    if missing_items:
        items = {**items, **await load_items(db, org_id, missing_items)}
    missing_wh = {w for _, w in pairs} - set(warehouses)
    if missing_wh:
        warehouses = {**warehouses, **await load_warehouses(db, org_id, missing_wh)}

    keys = [f"{rule.value}:{i}:{w}" for i, w in pairs for rule in STOCK_RULES]
    existing = await _unresolved(db, org_id, keys)
    computed_at = clock.now().isoformat()

    for (item_id, wh_id), bal in balances.items():
        policy = policies.get((item_id, wh_id))
        info, wh = items[item_id], warehouses[wh_id]
        available = bal.on_hand - bal.reserved
        reorder = policy.reorder_level if policy else None
        safety = policy.safety_stock if policy else None
        common = {
            "item": {"id": str(item_id), "sku": info.item.sku, "name": info.item.name},
            "warehouse": {"id": str(wh_id), "code": wh.code},
            "uom": info.uom_code,
            "values": {
                "on_hand": _q(bal.on_hand),
                "reserved": _q(bal.reserved),
                "available": _q(available),
                "reorder_level": _q(reorder),
                "safety_stock": _q(safety),
            },
            "computed_at": computed_at,
            "trigger": trigger,
        }

        key = f"{AlertRule.LOW_STOCK.value}:{item_id}:{wh_id}"
        if is_low(available, reorder):
            _raise_or_update(
                db,
                existing,
                org_id=org_id,
                key=key,
                rule=AlertRule.LOW_STOCK,
                severity=AlertSeverity.CRITICAL if available <= 0 else AlertSeverity.WARNING,
                title=f"{info.item.sku} is at or below its reorder level in {wh.code}",
                evidence={**common, "rule": "available <= reorder_level"},
                item_id=item_id,
                warehouse_id=wh_id,
            )
        else:
            _resolve(existing, key)

        key = f"{AlertRule.BELOW_SAFETY.value}:{item_id}:{wh_id}"
        if is_below_safety(bal.on_hand, safety):
            _raise_or_update(
                db,
                existing,
                org_id=org_id,
                key=key,
                rule=AlertRule.BELOW_SAFETY,
                severity=AlertSeverity.CRITICAL,
                title=f"{info.item.sku} is below safety stock in {wh.code}",
                evidence={**common, "rule": "on_hand < safety_stock"},
                item_id=item_id,
                warehouse_id=wh_id,
            )
        else:
            _resolve(existing, key)
    await db.flush()


async def evaluate_po_overdue(
    db: AsyncSession, org_id: uuid.UUID, today: date, po_ids: list[uuid.UUID] | None = None
) -> dict[str, int]:
    """PO_OVERDUE for ordered / partially received POs with an open line past its expected
    date. Limited to `po_ids` when given (after a receipt or date change), else all POs."""
    from app.procurement.models import POStatus, PurchaseOrder, PurchaseOrderLine

    open_qty = (
        PurchaseOrderLine.qty_ordered
        - PurchaseOrderLine.qty_accepted
        - PurchaseOrderLine.qty_cancelled
    )
    conditions = [
        PurchaseOrder.org_id == org_id,
        PurchaseOrder.status.in_([POStatus.ORDERED, POStatus.PARTIALLY_RECEIVED]),
        open_qty > 0,
        PurchaseOrderLine.expected_date < today,
    ]
    if po_ids is not None:
        conditions.append(PurchaseOrder.id.in_(po_ids))
    rows = (
        await db.execute(
            select(PurchaseOrder, PurchaseOrderLine, open_qty.label("open_qty"))
            .join(
                PurchaseOrderLine,
                and_(
                    PurchaseOrderLine.po_id == PurchaseOrder.id,
                    PurchaseOrderLine.org_id == PurchaseOrder.org_id,
                ),
            )
            .where(*conditions)
            .order_by(PurchaseOrder.id, PurchaseOrderLine.line_no)
        )
    ).all()
    overdue: dict[uuid.UUID, dict[str, Any]] = defaultdict(lambda: {"lines": []})
    for po, line, qty in rows:
        entry = overdue[po.id]
        entry["po"] = po
        entry["lines"].append(
            {
                "line_no": line.line_no,
                "item_id": str(line.item_id),
                "expected_date": line.expected_date.isoformat(),
                "days_overdue": (today - line.expected_date).days,
                "open_qty": _q(qty),
            }
        )

    stmt = select(Alert).where(
        Alert.org_id == org_id,
        Alert.rule == AlertRule.PO_OVERDUE,
        Alert.status != AlertStatus.RESOLVED,
    )
    if po_ids is not None:
        stmt = stmt.where(Alert.ref_id.in_(po_ids))
    existing = {a.dedupe_key: a for a in (await db.execute(stmt.with_for_update())).scalars()}

    for po_id, entry in overdue.items():
        po = entry["po"]
        worst = max(line["days_overdue"] for line in entry["lines"])
        _raise_or_update(
            db,
            existing,
            org_id=org_id,
            key=f"{AlertRule.PO_OVERDUE.value}:{po_id}",
            rule=AlertRule.PO_OVERDUE,
            severity=AlertSeverity.CRITICAL if worst > 7 else AlertSeverity.WARNING,
            title=f"{po.po_number} is {worst} day{'s' if worst != 1 else ''} overdue",
            evidence={
                "rule": (
                    "status in (ordered, partially_received) and open line expected_date < today"
                ),
                "po": {
                    "id": str(po_id),
                    "po_number": po.po_number,
                    "supplier_id": str(po.supplier_id),
                },
                "today": today.isoformat(),
                "lines": entry["lines"],
                "computed_at": clock.now().isoformat(),
            },
            ref_type="purchase_order",
            ref_id=po_id,
        )
    resolved = sum(
        _resolve(existing, key)
        for key in list(existing)
        if uuid.UUID(key.split(":", 1)[1]) not in overdue
    )
    await db.flush()
    return {"overdue": len(overdue), "resolved": resolved}
