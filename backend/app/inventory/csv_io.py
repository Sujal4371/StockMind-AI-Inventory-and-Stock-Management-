"""CSV import (items, stock policies, opening balances) and CSV exports (FR-INV-12).

Import format: one header row, then one row per item, or per item and warehouse.
  Required: sku, name, item_type, base_uom
  Optional: category ("Yarn / Cotton"; missing levels are created), standard_cost,
            description, is_active, warehouse (code), reorder_level, safety_stock,
            max_stock, reorder_qty, opening_qty
An item may appear on several rows (one per warehouse); its item fields must agree.

Imports are all-or-nothing: every row is validated first, and nothing is written if any
row fails. `dry_run=true` runs the same validation and reports what would happen.

Exports neutralise spreadsheet formulas: a cell starting with = + - @ tab or CR is prefixed
with an apostrophe, so opening the file in Excel can't execute anything.
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dbtypes import DataSource, q4
from app.core.deps import Principal, require_permission
from app.core.errors import AppError
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse
from app.database import get_db
from app.inventory.ledger import Movement, post_movements
from app.inventory.models import (
    Category,
    InventoryBalance,
    Item,
    ItemType,
    StockPolicy,
    StockTransaction,
    TxnType,
    Uom,
    Warehouse,
)
from app.inventory.schemas import ImportResult, ImportRowError, PolicyIn, normalize_sku
from app.inventory.status import balance_status
from app.inventory.views import category_paths
from app.platform.audit import record_audit

router = APIRouter(tags=["Inventory: CSV"])
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409, 413, 422)
}

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
MAX_EXPORT_ROWS = 50_000
REQUIRED = ("sku", "name", "item_type", "base_uom")
OPTIONAL = (
    "category",
    "standard_cost",
    "description",
    "is_active",
    "warehouse",
    "reorder_level",
    "safety_stock",
    "max_stock",
    "reorder_qty",
    "opening_qty",
)
ITEM_FIELDS = (
    "name",
    "item_type",
    "base_uom",
    "category",
    "standard_cost",
    "description",
    "is_active",
)
POLICY_FIELDS = ("reorder_level", "safety_stock", "max_stock", "reorder_qty")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def csv_response(filename: str, header: list[str], rows: list[list[Any]]) -> StreamingResponse:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    data = "﻿" + buf.getvalue()  # BOM so Excel detects UTF-8
    return StreamingResponse(
        iter([data.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Import ───────────────────────────────────────────────────────────────────


@dataclass
class ItemPlan:
    row: int
    sku: str
    values: dict[str, Any]
    existing: Item | None = None


PolicyPlan = tuple[int, str, uuid.UUID, dict[str, Decimal | None]]


@dataclass
class Plan:
    items: dict[str, ItemPlan] = field(default_factory=dict)
    categories: dict[str, uuid.UUID | None] = field(default_factory=dict)  # path -> id (None=new)
    policies: list[PolicyPlan] = field(default_factory=list)
    openings: list[tuple[int, str, uuid.UUID, Decimal]] = field(default_factory=list)
    errors: list[ImportRowError] = field(default_factory=list)

    def error(self, row: int, column: str | None, message: str) -> None:
        if len(self.errors) < 200:
            self.errors.append(ImportRowError(row=row, column=column, message=message))


def _decimal(plan: Plan, row: int, column: str, raw: str, *, places: int = 4) -> Decimal | None:
    raw = raw.strip().replace(",", "")
    if raw == "":
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        plan.error(row, column, f"'{raw}' is not a number.")
        return None
    if not value.is_finite() or value < 0:
        plan.error(row, column, "Must be zero or more.")
        return None
    if -value.as_tuple().exponent > places:  # type: ignore[operator]
        plan.error(row, column, f"At most {places} decimal places.")
        return None
    return value


def _bool(plan: Plan, row: int, raw: str) -> bool | None:
    raw = raw.strip().lower()
    if raw == "":
        return None
    if raw in ("true", "yes", "1", "y"):
        return True
    if raw in ("false", "no", "0", "n"):
        return False
    plan.error(row, "is_active", "Use true or false.")
    return None


async def _has_history(
    db: AsyncSession, org_id: uuid.UUID, item_id: uuid.UUID, warehouse_id: uuid.UUID | None = None
) -> bool:
    stmt = select(StockTransaction.id).where(
        StockTransaction.org_id == org_id, StockTransaction.item_id == item_id
    )
    if warehouse_id:
        stmt = stmt.where(StockTransaction.warehouse_id == warehouse_id)
    return (await db.execute(stmt.limit(1))).first() is not None


async def _build_plan(db: AsyncSession, principal: Principal, content: bytes) -> tuple[Plan, int]:
    org_id = principal.org_id
    plan = Plan()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError(400, "CSV_INVALID", "The file must be UTF-8 encoded CSV.") from exc
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    missing = [c for c in REQUIRED if c not in header]
    unknown = [c for c in header if c and c not in REQUIRED + OPTIONAL]
    if missing:
        raise AppError(400, "CSV_INVALID", f"Missing required column(s): {', '.join(missing)}.")
    if unknown:
        raise AppError(400, "CSV_INVALID", f"Unknown column(s): {', '.join(unknown)}.")
    reader.fieldnames = header
    rows = list(reader)
    if len(rows) > MAX_ROWS:
        raise AppError(400, "CSV_INVALID", f"At most {MAX_ROWS} rows per file.")

    uoms = {
        u.code: u
        for u in (
            await db.execute(select(Uom).where(or_(Uom.org_id.is_(None), Uom.org_id == org_id)))
        ).scalars()
    }
    warehouses = {
        w.code: w
        for w in (await db.execute(select(Warehouse).where(Warehouse.org_id == org_id))).scalars()
    }
    paths = await category_paths(db, org_id)
    path_ids = {path.lower(): cid for cid, (path, _) in paths.items()}
    can_adjust = principal.has(Permission.STOCK_ADJUST)
    seen_pairs: set[tuple[str, str]] = set()

    skus = set()
    for raw in rows:
        try:
            skus.add(normalize_sku(raw.get("sku") or ""))
        except ValueError:
            pass
    existing_items: dict[str, Item] = {}
    if skus:
        stmt = select(Item).where(Item.org_id == org_id, Item.sku.in_(skus))
        existing_items = {i.sku: i for i in (await db.execute(stmt)).scalars()}

    for index, raw_row in enumerate(rows, start=2):  # row 1 is the header
        raw = {k: (v or "") for k, v in raw_row.items() if k}
        try:
            sku = normalize_sku(raw["sku"])
        except ValueError as exc:
            plan.error(index, "sku", str(exc))
            continue

        values: dict[str, Any] = {}
        name = raw["name"].strip()
        if not name or len(name) > 255:
            plan.error(index, "name", "Name is required (at most 255 characters).")
        values["name"] = name
        try:
            values["item_type"] = ItemType(raw["item_type"].strip().lower())
        except ValueError:
            plan.error(index, "item_type", f"Use one of: {', '.join(t.value for t in ItemType)}.")
            values["item_type"] = None
        uom = uoms.get(raw["base_uom"].strip().lower())
        if uom is None:
            plan.error(index, "base_uom", f"Unknown unit '{raw['base_uom']}'.")
        values["base_uom"] = uom.id if uom else None
        cat_raw = raw.get("category", "").strip()
        values["category"] = None
        if cat_raw:
            parts = [p.strip() for p in cat_raw.split("/") if p.strip()]
            if len(parts) > 3:
                plan.error(index, "category", "Categories can be at most 3 levels deep.")
            else:
                for depth in range(1, len(parts) + 1):
                    sub = " / ".join(parts[:depth])
                    plan.categories.setdefault(sub, path_ids.get(sub.lower()))
                values["category"] = " / ".join(parts)
        values["standard_cost"] = _decimal(
            plan, index, "standard_cost", raw.get("standard_cost", "")
        )
        values["description"] = raw.get("description", "").strip() or None
        values["is_active"] = _bool(plan, index, raw.get("is_active", ""))

        current = plan.items.get(sku)
        if current is None:
            plan.items[sku] = ItemPlan(index, sku, values, existing_items.get(sku))
        else:
            for key in ITEM_FIELDS:
                mine, theirs = values.get(key), current.values.get(key)
                if mine not in (None, "") and theirs not in (None, "") and mine != theirs:
                    plan.error(index, key, f"Conflicts with row {current.row} for {sku}.")

        existing = existing_items.get(sku)
        if existing and uom and existing.base_uom_id != uom.id:
            if await _has_history(db, org_id, existing.id):
                plan.error(
                    index, "base_uom", "Can't change the base unit of an item with stock history."
                )

        wh_code = raw.get("warehouse", "").strip().upper()
        policy_vals = {k: _decimal(plan, index, k, raw.get(k, "")) for k in POLICY_FIELDS}
        opening = _decimal(plan, index, "opening_qty", raw.get("opening_qty", ""))
        wants_wh = any(v is not None for v in policy_vals.values()) or opening is not None
        if not wh_code:
            if wants_wh:
                plan.error(index, "warehouse", "Policies and opening stock need a warehouse code.")
            continue
        wh = warehouses.get(wh_code)
        if wh is None:
            plan.error(index, "warehouse", f"Unknown warehouse '{wh_code}'.")
            continue
        if (sku, wh_code) in seen_pairs:
            plan.error(index, "warehouse", f"{sku} appears twice for {wh_code}.")
            continue
        seen_pairs.add((sku, wh_code))
        if any(v is not None for v in policy_vals.values()):
            if policy_vals["reorder_qty"] is not None and policy_vals["reorder_qty"] <= 0:
                plan.error(index, "reorder_qty", "Must be greater than zero.")
            max_stock = policy_vals["max_stock"]
            if max_stock is not None and max_stock < (policy_vals["reorder_level"] or 0):
                plan.error(index, "max_stock", "Must be at least the reorder level.")
            plan.policies.append((index, sku, wh.id, policy_vals))
        if opening is not None and opening > 0:
            if not can_adjust:
                plan.error(index, "opening_qty", "Opening stock needs the stock.adjust permission.")
            elif existing is not None and await _has_history(db, org_id, existing.id, wh.id):
                plan.error(index, "opening_qty", f"{sku} already has stock history in {wh_code}.")
            plan.openings.append((index, sku, wh.id, opening))
    return plan, len(rows)


async def _apply_plan(db: AsyncSession, principal: Principal, plan: Plan) -> tuple[int, int]:
    from app.inventory.stock_router import set_policy

    org_id = principal.org_id
    for path in sorted(plan.categories, key=lambda p: p.count(" / ")):  # shallowest first
        if plan.categories[path] is not None:
            continue
        parts = path.split(" / ")
        parent = plan.categories.get(" / ".join(parts[:-1])) if len(parts) > 1 else None
        cat = Category(org_id=org_id, parent_id=parent, name=parts[-1])
        db.add(cat)
        await db.flush()
        plan.categories[path] = cat.id

    created = updated = 0
    item_ids: dict[str, uuid.UUID] = {}
    for sku, ip in plan.items.items():
        v = ip.values
        category_id = plan.categories.get(v["category"]) if v["category"] else None
        if ip.existing is None:
            item = Item(
                org_id=org_id,
                sku=sku,
                name=v["name"],
                item_type=v["item_type"],
                base_uom_id=v["base_uom"],
                category_id=category_id,
                standard_cost=v["standard_cost"] or Decimal(0),
                description=v["description"],
                is_active=True if v["is_active"] is None else v["is_active"],
                data_source=DataSource.IMPORT,
                created_by=principal.user_id,
            )
            db.add(item)
            await db.flush()
            created += 1
        else:
            item = ip.existing
            item.name = v["name"]
            item.item_type = v["item_type"]
            item.base_uom_id = v["base_uom"]
            if v["category"] is not None:
                item.category_id = category_id
            if v["standard_cost"] is not None:
                item.standard_cost = v["standard_cost"]
            if v["description"] is not None:
                item.description = v["description"]
            if v["is_active"] is not None:
                item.is_active = v["is_active"]
            item.version += 1
            updated += 1
        item_ids[sku] = item.id
    await db.flush()

    for _, sku, wh_id, vals in plan.policies:
        await set_policy(
            db,
            principal,
            PolicyIn(
                item_id=item_ids[sku],
                warehouse_id=wh_id,
                reorder_level=vals["reorder_level"] or 0,
                safety_stock=vals["safety_stock"] or 0,
                max_stock=vals["max_stock"],
                reorder_qty=vals["reorder_qty"],
            ),
            audit=False,
        )
    openings = [o for o in plan.openings if o[3] > 0]
    if openings:
        await post_movements(
            db,
            org_id,
            principal.user_id,
            [
                Movement(
                    item_ids[sku],
                    wh_id,
                    TxnType.OPENING_BALANCE,
                    q4(qty),
                    notes="CSV import",
                    data_source=DataSource.IMPORT,
                )
                for _, sku, wh_id, qty in openings
            ],
        )
    return created, updated


@router.post(
    "/items/import",
    response_model=ImportResult,
    responses=_ERRORS,
    summary="Import items, stock policies and opening balances from CSV",
)
async def import_items(
    file: UploadFile = File(..., description="UTF-8 CSV, at most 2 MB and 5,000 rows"),
    dry_run: bool = Query(True, description="Validate only; write nothing"),
    principal: Principal = Depends(require_permission(Permission.ITEMS_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> Any:
    content = await file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise AppError(413, "PAYLOAD_TOO_LARGE", "The file is larger than 2 MB.")
    plan, row_count = await _build_plan(db, principal, content)
    result = ImportResult(
        dry_run=dry_run,
        rows=row_count,
        items_created=sum(1 for p in plan.items.values() if p.existing is None),
        items_updated=sum(1 for p in plan.items.values() if p.existing is not None),
        policies_set=len(plan.policies),
        opening_balances=len([o for o in plan.openings if o[3] > 0]),
        errors=plan.errors,
    )
    if dry_run:
        await db.rollback()
        return result
    if plan.errors:
        await db.rollback()
        raise AppError(
            422,
            "CSV_INVALID",
            f"{len(plan.errors)} row error(s); nothing was imported.",
            {"errors": [e.model_dump() for e in plan.errors]},
        )
    created, updated = await _apply_plan(db, principal, plan)
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="item.import",
        entity_type="item",
        after={
            "file": file.filename,
            "rows": row_count,
            "items_created": created,
            "items_updated": updated,
            "policies_set": len(plan.policies),
            "opening_balances": result.opening_balances,
        },
    )
    await db.commit()
    return JSONResponse(result.model_dump(mode="json"))


# ── Exports ──────────────────────────────────────────────────────────────────


@router.get("/items/export.csv", responses=_ERRORS, summary="Export items as CSV")
async def export_items(
    principal: Principal = Depends(require_permission(Permission.ITEMS_READ)),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    paths = await category_paths(db, principal.org_id)
    rows = (
        await db.execute(
            select(Item, Uom.code)
            .join(Uom, Uom.id == Item.base_uom_id)
            .where(Item.org_id == principal.org_id)
            .order_by(Item.sku)
        )
    ).all()
    return csv_response(
        "items.csv",
        [
            "sku", "name", "item_type", "category", "base_uom", "standard_cost",
            "description", "is_active", "data_source",
        ],
        [
            [
                i.sku,
                i.name,
                i.item_type.value,
                paths[i.category_id][0] if i.category_id in paths else "",
                code,
                f"{i.standard_cost:.4f}",
                i.description or "",
                "true" if i.is_active else "false",
                i.data_source.value,
            ]
            for i, code in rows
        ],
    )  # fmt: skip


@router.get("/inventory/balances/export.csv", responses=_ERRORS, summary="Export stock balances")
async def export_balances(
    principal: Principal = Depends(require_permission(Permission.STOCK_READ)),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    org_id = principal.org_id
    rows = (
        await db.execute(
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
            .order_by(Item.sku, Warehouse.code)
        )
    ).all()
    out = []
    for b, i, code, w, p in rows:
        reorder = p.reorder_level if p else None
        safety = p.safety_stock if p else None
        out.append(
            [
                i.sku,
                i.name,
                w.code,
                code,
                f"{b.on_hand:.4f}",
                f"{b.reserved:.4f}",
                f"{b.on_hand - b.reserved:.4f}",
                f"{reorder:.4f}" if reorder is not None else "",
                f"{safety:.4f}" if safety is not None else "",
                balance_status(b.on_hand, b.reserved, reorder, safety).value,
                f"{(b.on_hand * i.standard_cost):.2f}",
            ]
        )
    return csv_response(
        "stock-balances.csv",
        [
            "sku", "name", "warehouse", "uom", "on_hand", "reserved", "available",
            "reorder_level", "safety_stock", "status", "value_inr",
        ],
        out,
    )  # fmt: skip


@router.get("/inventory/transactions/export.csv", responses=_ERRORS, summary="Export movements")
async def export_transactions(
    item_id: uuid.UUID | None = None,
    warehouse_id: uuid.UUID | None = None,
    txn_type: list[TxnType] | None = Query(None),
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    principal: Principal = Depends(require_permission(Permission.STOCK_READ)),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    from app.inventory.stock_router import txn_conditions

    org_id = principal.org_id
    conditions = txn_conditions(org_id, item_id, warehouse_id, txn_type, occurred_from, occurred_to)
    count = (
        await db.execute(select(func.count()).select_from(StockTransaction).where(*conditions))
    ).scalar_one()
    if count > MAX_EXPORT_ROWS:
        raise AppError(
            400, "EXPORT_TOO_LARGE", f"{count} rows; narrow the filters to 50,000 or fewer."
        )
    rows = (
        await db.execute(
            select(StockTransaction, Item.sku, Item.name, Uom.code, Warehouse.code)
            .join(Item, and_(Item.id == StockTransaction.item_id, Item.org_id == org_id))
            .join(Uom, Uom.id == Item.base_uom_id)
            .join(
                Warehouse,
                and_(Warehouse.id == StockTransaction.warehouse_id, Warehouse.org_id == org_id),
            )
            .where(*conditions)
            .order_by(StockTransaction.occurred_at, StockTransaction.posted_at, StockTransaction.id)
        )
    ).all()
    return csv_response(
        "stock-movements.csv",
        [
            "occurred_at", "posted_at", "type", "direction", "sku", "item", "warehouse",
            "quantity", "uom", "balance_after", "unit_cost", "reference_type", "reference_id",
            "reason_code", "notes", "data_source", "id",
        ],
        [
            [
                t.occurred_at.isoformat(),
                t.posted_at.isoformat(),
                t.txn_type.value,
                "in" if t.direction > 0 else "out",
                sku,
                name,
                wh,
                f"{t.quantity:.4f}",
                uom,
                f"{t.balance_after:.4f}",
                f"{t.unit_cost:.4f}" if t.unit_cost is not None else "",
                t.reference_type or "",
                str(t.reference_id) if t.reference_id else "",
                t.reason_code.value if t.reason_code else "",
                t.notes or "",
                t.data_source.value,
                str(t.id),
            ]
            for t, sku, name, uom, wh in rows
        ],
    )  # fmt: skip
