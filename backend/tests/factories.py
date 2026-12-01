"""Helpers that create Phase 3 records through the public API (never by direct SQL), so
tests exercise the same validation and business rules as real users."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from httpx import AsyncClient, Response

from tests.conftest import Session

API = "/api/v1"


def days_ahead(n: int) -> str:
    """An ISO date n days after today in the test organisations' time zone. Tests never use
    fixed calendar dates, so the suite doesn't start failing once those dates have passed."""
    return (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=n)).isoformat()


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


def ok(res: Response, expect: int = 200) -> Any:
    assert res.status_code == expect, res.text
    return res.json() if res.content else None


async def uom_id(client: AsyncClient, s: Session, code: str) -> str:
    uoms = ok(await client.get(f"{API}/uoms", headers=s.headers))
    return next(u["id"] for u in uoms if u["code"] == code)


async def make_item(
    client: AsyncClient,
    s: Session,
    sku: str | None = None,
    item_type: str = "raw_material",
    uom: str = "kg",
    cost: str = "100",
    **extra: Any,
) -> dict[str, Any]:
    body = {
        "sku": sku or f"SKU-{uuid.uuid4().hex[:8]}",
        "name": extra.pop("name", f"Item {sku or ''}".strip()),
        "item_type": item_type,
        "base_uom_id": await uom_id(client, s, uom),
        "standard_cost": cost,
        **extra,
    }
    return ok(await client.post(f"{API}/items", headers=s.headers, json=body), 201)


async def make_warehouse(
    client: AsyncClient, s: Session, code: str | None = None, name: str | None = None
) -> dict[str, Any]:
    code = code or f"WH{uuid.uuid4().hex[:4].upper()}"
    body = {"code": code, "name": name or f"Warehouse {code}"}
    return ok(await client.post(f"{API}/warehouses", headers=s.headers, json=body), 201)


async def post_move(
    client: AsyncClient,
    s: Session,
    type_: str,
    item_id: str,
    warehouse_id: str,
    quantity: str,
    expect: int = 201,
    **extra: Any,
) -> Any:
    body: dict[str, Any] = {
        "type": type_,
        "item_id": item_id,
        "warehouse_id": warehouse_id,
        "quantity": quantity,
        **extra,
    }
    if type_ in ("adjustment_in", "adjustment_out"):
        body.setdefault("reason_code", "count_correction")
    res = await client.post(
        f"{API}/inventory/transactions", headers={**s.headers, **key()}, json=body
    )
    assert res.status_code == expect, res.text
    return res.json()


async def stock_in(
    client: AsyncClient, s: Session, item_id: str, warehouse_id: str, quantity: str
) -> Any:
    return await post_move(client, s, "adjustment_in", item_id, warehouse_id, quantity)


async def balance(
    client: AsyncClient, s: Session, item_id: str, warehouse_id: str
) -> dict[str, Any] | None:
    page = ok(
        await client.get(
            f"{API}/inventory/balances",
            headers=s.headers,
            params={"item_id": item_id, "warehouse_id": warehouse_id, "include_inactive": True},
        )
    )
    return page["items"][0] if page["items"] else None


async def set_policy(
    client: AsyncClient,
    s: Session,
    item_id: str,
    warehouse_id: str,
    reorder_level: str = "0",
    safety_stock: str = "0",
    **extra: Any,
) -> dict[str, Any]:
    body = {
        "item_id": item_id,
        "warehouse_id": warehouse_id,
        "reorder_level": reorder_level,
        "safety_stock": safety_stock,
        **extra,
    }
    return ok(await client.put(f"{API}/inventory/policies", headers=s.headers, json=body))


# ── Production ───────────────────────────────────────────────────────────────


async def make_line(
    client: AsyncClient, s: Session, code: str | None = None, capacity: str = "100"
) -> dict[str, Any]:
    code = code or f"L{uuid.uuid4().hex[:4].upper()}"
    body = {"code": code, "name": f"Line {code}", "capacity_units_per_day": capacity}
    return ok(await client.post(f"{API}/production/lines", headers=s.headers, json=body), 201)


async def make_bom(
    client: AsyncClient,
    s: Session,
    item_id: str,
    lines: list[tuple[str, str, str]],
    output_quantity: str = "1",
    expect: int = 201,
    **extra: Any,
) -> Any:
    body = {
        "item_id": item_id,
        "output_quantity": output_quantity,
        "lines": [
            {"component_item_id": c, "qty_per_output": q, "scrap_pct": scrap}
            for c, q, scrap in lines
        ],
        **extra,
    }
    res = await client.post(f"{API}/production/boms", headers=s.headers, json=body)
    assert res.status_code == expect, res.text
    return res.json()


async def make_order(
    client: AsyncClient,
    s: Session,
    item_id: str,
    line_id: str,
    warehouse_id: str,
    quantity: str = "10",
    start: str | None = None,  # default: 13 days ahead
    end: str | None = None,  # default: 17 days ahead
    priority: int = 3,
    expect: int = 201,
    **extra: Any,
) -> Any:
    body = {
        "item_id": item_id,
        "line_id": line_id,
        "warehouse_id": warehouse_id,
        "quantity": quantity,
        "planned_start": start or days_ahead(13),
        "planned_end": end or days_ahead(17),
        "priority": priority,
        **extra,
    }
    res = await client.post(f"{API}/production/orders", headers=s.headers, json=body)
    assert res.status_code == expect, res.text
    return res.json()


async def order_action(
    client: AsyncClient,
    s: Session,
    order: dict[str, Any],
    action: str,
    expect: int = 200,
    **body: Any,
) -> Any:
    res = await client.post(
        f"{API}/production/orders/{order['id']}/{action}",
        headers={**s.headers, **key()},
        json={"version": order["version"], **body},
    )
    assert res.status_code == expect, res.text
    return res.json()


# ── Procurement ──────────────────────────────────────────────────────────────


async def make_supplier(
    client: AsyncClient, s: Session, code: str | None = None, **extra: Any
) -> dict[str, Any]:
    code = code or f"S{uuid.uuid4().hex[:5].upper()}"
    body = {"code": code, "name": extra.pop("name", f"Supplier {code}"), **extra}
    return ok(await client.post(f"{API}/suppliers", headers=s.headers, json=body), 201)


async def set_supplier_item(
    client: AsyncClient,
    s: Session,
    supplier_id: str,
    item_id: str,
    unit_price: str,
    lead_time_days: int = 7,
    expect: int = 200,
    **extra: Any,
) -> Any:
    body = {"unit_price": unit_price, "lead_time_days": lead_time_days, **extra}
    res = await client.put(
        f"{API}/suppliers/{supplier_id}/items/{item_id}", headers=s.headers, json=body
    )
    assert res.status_code == expect, res.text
    return res.json()


async def make_po(
    client: AsyncClient,
    s: Session,
    supplier_id: str,
    lines: list[tuple[str, str] | tuple[str, str, str]],
    expected_date: str | None = None,  # default: 21 days ahead
    expect: int = 201,
    **extra: Any,
) -> Any:
    body = {
        "supplier_id": supplier_id,
        "expected_date": expected_date or days_ahead(21),
        "lines": [
            {"item_id": ln[0], "quantity": ln[1], **({"unit_price": ln[2]} if len(ln) > 2 else {})}
            for ln in lines
        ],
        **extra,
    }
    res = await client.post(
        f"{API}/procurement/purchase-orders", headers={**s.headers, **key()}, json=body
    )
    assert res.status_code == expect, res.text
    return res.json()


async def po_action(
    client: AsyncClient,
    s: Session,
    po: dict[str, Any],
    action: str,
    expect: int = 200,
    **body: Any,
) -> Any:
    res = await client.post(
        f"{API}/procurement/purchase-orders/{po['id']}/{action}",
        headers=s.headers,
        json={"version": po["version"], **body},
    )
    assert res.status_code == expect, res.text
    return res.json()


async def receive(
    client: AsyncClient,
    s: Session,
    po: dict[str, Any],
    warehouse_id: str,
    lines: list[tuple[str, str] | tuple[str, str, str, str]],
    receipt_date: str | None = None,
    expect: int = 201,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> Any:
    """lines: (po_line_id, accepted) or (po_line_id, accepted, rejected, reason)."""
    body: dict[str, Any] = {
        "warehouse_id": warehouse_id,
        "lines": [
            {
                "po_line_id": ln[0],
                "qty_received": str(Decimal(ln[1]) + Decimal(ln[2] if len(ln) > 2 else 0)),
                "qty_accepted": ln[1],
                **({"qty_rejected": ln[2], "rejection_reason": ln[3]} if len(ln) > 2 else {}),
            }
            for ln in lines
        ],
        **extra,
    }
    if receipt_date:
        body["receipt_date"] = receipt_date
    res = await client.post(
        f"{API}/procurement/purchase-orders/{po['id']}/receipts",
        headers={**s.headers, **(headers or key())},
        json=body,
    )
    assert res.status_code == expect, res.text
    return res.json()
