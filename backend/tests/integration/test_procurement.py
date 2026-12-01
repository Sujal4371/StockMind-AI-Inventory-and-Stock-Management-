"""Procurement: suppliers and catalogue, quotations, requisitions, purchase orders with
approval rules, goods receipts, delivery reliability and overdue alerts
(Phase 1 PROC-01 … PROC-10)."""

from __future__ import annotations

import statistics
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import text

import app.alerts.jobs  # noqa: F401  (registers the overdue-check job handler)
from app.database import SessionLocal, set_tenant
from app.platform import jobs
from app.procurement import receipts as receipts_module
from tests.conftest import Session, create_user, make_client, owner_conn
from tests.factories import (
    API,
    balance,
    key,
    make_bom,
    make_item,
    make_line,
    make_order,
    make_po,
    make_supplier,
    make_warehouse,
    ok,
    order_action,
    po_action,
    receive,
    set_supplier_item,
    stock_in,
    uom_id,
)

PO_URL = f"{API}/procurement/purchase-orders"


def today() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def iso(d: date) -> str:
    return d.isoformat()


async def place(
    client: AsyncClient,
    creator: Session,
    approver: Session,
    supplier_id: str,
    lines: list[Any],
    expected: date | None = None,
) -> dict[str, Any]:
    """Draft → submit → approve → mark ordered."""
    po = await make_po(
        client, creator, supplier_id, lines, expected_date=iso(expected or today() + timedelta(7))
    )
    po = await po_action(client, creator, po, "submit")
    po = await po_action(client, approver, po, "approve")
    return await po_action(client, creator, po, "mark-ordered")


async def _people(client: AsyncClient, admin: Session) -> dict[str, Session]:
    return {
        "buyer": await create_user(client, admin, "procurement_manager"),
        "buyer2": await create_user(client, admin, "procurement_manager"),
        "stores": await create_user(client, admin, "inventory_manager"),
        "owner": await create_user(client, admin, "business_owner"),
    }


# ── Suppliers and catalogue ──────────────────────────────────────────────────


async def test_supplier_registration_and_catalogue(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    buyer = people["buyer"]
    s1 = await make_supplier(
        client,
        buyer,
        "arvind",
        name="Arvind Yarns",
        gstin="27aapfu0939f1zv",
        phone="+91 22 1234 5678",
    )
    assert s1["code"] == "ARVIND" and s1["gstin"] == "27AAPFU0939F1ZV"
    assert s1["payment_terms_days"] == 30 and s1["default_lead_time_days"] == 7
    bad = await client.post(
        f"{API}/suppliers",
        headers=buyer.headers,
        json={"code": "X", "name": "X", "gstin": "27AAPFU0939F1Z"},
    )
    assert bad.status_code == 400
    dup = await client.post(
        f"{API}/suppliers", headers=buyer.headers, json={"code": "ARVIND", "name": "x"}
    )
    assert dup.json()["detail"]["code"] == "DUPLICATE_CODE"
    denied = await client.post(
        f"{API}/suppliers", headers=people["stores"].headers, json={"code": "Y", "name": "Y"}
    )
    assert denied.status_code == 403

    yarn = await make_item(client, admin, sku="YRN-30")
    entry = await set_supplier_item(
        client, buyer, s1["id"], yarn["id"], "180", lead_time_days=10, moq_base="500"
    )
    assert (
        entry["unit_price"] == "180.0000"
        and entry["moq_base"] == "500.0000"
        and entry["version"] == 1
    )
    again = await set_supplier_item(client, buyer, s1["id"], yarn["id"], "185", expect=400)
    assert again["detail"]["code"] == "VERSION_REQUIRED"
    entry = await set_supplier_item(
        client, buyer, s1["id"], yarn["id"], "185", version=1, is_preferred=True
    )
    assert entry["version"] == 2 and entry["is_preferred"] is True

    s2 = await make_supplier(client, buyer, "VARDHMAN")
    await set_supplier_item(
        client, buyer, s2["id"], yarn["id"], "178", lead_time_days=14, is_preferred=True
    )
    offers = ok(
        await client.get(f"{API}/items/{yarn['id']}/supplier-offers", headers=buyer.headers)
    )
    assert [(o["supplier"]["code"], o["is_preferred"]) for o in offers] == [
        ("VARDHMAN", True),
        ("ARVIND", False),
    ]
    detail = ok(await client.get(f"{API}/items/{yarn['id']}", headers=buyer.headers))
    assert detail["suppliers"][0]["supplier_code"] == "VARDHMAN"

    history = ok(await client.get(f"{API}/items/{yarn['id']}/price-history", headers=buyer.headers))
    assert sorted((h["supplier"]["code"], h["unit_price"]) for h in history) == [
        ("ARVIND", "180.0000"),
        ("ARVIND", "185.0000"),
        ("VARDHMAN", "178.0000"),
    ]
    assert {h["source"] for h in history} == {"catalogue"}

    listed = ok(
        await client.get(f"{API}/suppliers", headers=buyer.headers, params={"item_id": yarn["id"]})
    )
    assert listed["total"] == 2 and all(s["item_count"] == 1 for s in listed["items"])
    upd = ok(
        await client.patch(
            f"{API}/suppliers/{s2['id']}",
            headers=buyer.headers,
            json={"version": 1, "is_active": False},
        )
    )
    assert upd["is_active"] is False and upd["version"] == 2
    assert ok(await client.get(f"{API}/suppliers", headers=buyer.headers))["total"] == 1


async def test_quotes_are_compared_per_base_unit(client: AsyncClient, admin) -> None:
    buyer = (await _people(client, admin))["buyer"]
    yarn = await make_item(client, admin, sku="YRN-40")
    bag = await uom_id(client, admin, "bag")
    ok(
        await client.put(
            f"{API}/items/{yarn['id']}/uom-conversions",
            headers=admin.headers,
            json={"uom_id": bag, "factor_to_base": "50"},
        )
    )
    qa = await make_supplier(client, buyer, "QA")
    qb = await make_supplier(client, buyer, "QB")
    qc = await make_supplier(client, buyer, "QC")

    async def quote(
        supplier: dict, price: str, quote_date: date, valid_days: int, **line: Any
    ) -> dict:
        body = {
            "supplier_id": supplier["id"],
            "quote_date": iso(quote_date),
            "valid_until": iso(quote_date + timedelta(valid_days)),
            "lines": [{"item_id": yarn["id"], "quantity": "20", "unit_price": price, **line}],
        }
        return ok(
            await client.post(f"{API}/procurement/quotations", headers=buyer.headers, json=body),
            201,
        )

    a = await quote(qa, "9000", today(), 30, uom_id=bag, lead_time_days=7)  # ₹9,000 per 50 kg bag
    assert (
        a["lines"][0]["unit_price_base"] == "180.0000"
        and a["lines"][0]["quantity_base"] == "1000.0000"
    )
    assert a["total_amount"] == "180000.00"
    b = await quote(qb, "175", today() - timedelta(2), 30, lead_time_days=12)
    c = await quote(qc, "150", today() - timedelta(30), 29)  # expired yesterday
    assert c["is_expired"] is True

    cmp_ = ok(
        await client.get(
            f"{API}/procurement/quotations/compare",
            headers=buyer.headers,
            params={"item_id": yarn["id"]},
        )
    )
    rows = {r["number"]: r for r in cmp_["rows"]}
    assert cmp_["best_quotation_id"] == b["id"]
    assert (rows[b["number"]]["rank"], rows[b["number"]]["is_best"]) == (1, True)
    assert (rows[a["number"]]["rank"], rows[a["number"]]["difference_vs_best_pct"]) == (2, "2.86")
    assert (
        rows[c["number"]]["rank"] is None
        and rows[c["number"]]["difference_vs_best_pct"] == "-14.29"
    )
    assert any("expired" in n for n in cmp_["notes"]) and "per kg" in cmp_["notes"][0]
    assert [r["number"] for r in cmp_["rows"]] == [b["number"], a["number"], c["number"]]

    expired = await client.post(
        f"{API}/procurement/quotations/{c['id']}/accept", headers=buyer.headers, json={"version": 1}
    )
    assert expired.status_code == 409 and expired.json()["detail"]["code"] == "QUOTATION_EXPIRED"
    accepted = ok(
        await client.post(
            f"{API}/procurement/quotations/{b['id']}/accept",
            headers=buyer.headers,
            json={"version": 1, "update_catalogue": True},
        )
    )
    assert accepted["status"] == "accepted"
    offers = ok(
        await client.get(f"{API}/items/{yarn['id']}/supplier-offers", headers=buyer.headers)
    )
    assert [(o["supplier"]["code"], o["unit_price"], o["lead_time_days"]) for o in offers] == [
        ("QB", "175.0000", 12)
    ]
    history = ok(await client.get(f"{API}/items/{yarn['id']}/price-history", headers=buyer.headers))
    assert [(h["source"], h["unit_price"]) for h in history] == [("quotation", "175.0000")]

    future = await client.post(
        f"{API}/procurement/quotations",
        headers=buyer.headers,
        json={
            "supplier_id": qa["id"],
            "quote_date": iso(today() + timedelta(1)),
            "valid_until": iso(today() + timedelta(10)),
            "lines": [{"item_id": yarn["id"], "quantity": "1", "unit_price": "1"}],
        },
    )
    assert future.status_code == 400


# ── Requisitions ─────────────────────────────────────────────────────────────


async def test_requisition_approval_and_conversion(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    buyer, stores = people["buyer"], people["stores"]
    yarn = await make_item(client, admin, sku="YRN-50")
    dye = await make_item(client, admin, sku="DYE-50")
    s1 = await make_supplier(client, buyer, "S1")
    s2 = await make_supplier(client, buyer, "S2")
    await set_supplier_item(
        client, buyer, s2["id"], dye["id"], "500", lead_time_days=12, is_preferred=True
    )

    body = {
        "source": "alert",
        "source_ref": "LOW_STOCK",
        "lines": [
            {
                "item_id": yarn["id"],
                "quantity": "100",
                "suggested_supplier_id": s1["id"],
                "suggested_unit_price": "180",
            },
            {"item_id": dye["id"], "quantity": "200"},
        ],
    }
    pr = ok(
        await client.post(f"{API}/procurement/requisitions", headers=stores.headers, json=body), 201
    )
    assert pr["number"].startswith("PR-") and pr["status"] == "draft"
    assert pr["allowed_actions"] == ["edit", "submit", "cancel"]
    url = f"{API}/procurement/requisitions/{pr['id']}"
    pr = ok(
        await client.post(f"{url}/submit", headers=stores.headers, json={"version": pr["version"]})
    )
    assert pr["status"] == "submitted"
    no_perm = await client.post(
        f"{url}/approve", headers=stores.headers, json={"version": pr["version"]}
    )
    assert no_perm.status_code == 403
    no_reason = await client.post(
        f"{url}/reject", headers=buyer.headers, json={"version": pr["version"]}
    )
    assert no_reason.status_code == 400
    pr = ok(
        await client.post(f"{url}/approve", headers=buyer.headers, json={"version": pr["version"]})
    )
    assert pr["status"] == "approved" and pr["decided_by"] == buyer.user_id

    converted = ok(
        await client.post(f"{url}/convert", headers=buyer.headers, json={"version": pr["version"]}),
        201,
    )
    assert converted["requisition"]["status"] == "converted"
    pos = {p["supplier"]["code"]: p for p in converted["purchase_orders"]}
    assert (pos["S1"]["total_amount"], pos["S2"]["total_amount"]) == ("18000.00", "100000.00")
    assert all(p["status"] == "draft" and p["requisition_id"] == pr["id"] for p in pos.values())
    assert pos["S2"]["expected_date"] == iso(today() + timedelta(12))  # supplier lead time
    assert sorted(converted["requisition"]["po_ids"]) == sorted(p["id"] for p in pos.values())

    # Self-approval is blocked; conversion needs a supplier for every line.
    own = ok(
        await client.post(
            f"{API}/procurement/requisitions",
            headers=buyer.headers,
            json={"lines": [{"item_id": yarn["id"], "quantity": "1"}]},
        ),
        201,
    )
    own_url = f"{API}/procurement/requisitions/{own['id']}"
    own = ok(await client.post(f"{own_url}/submit", headers=buyer.headers, json={"version": 1}))
    self_ = await client.post(
        f"{own_url}/approve", headers=buyer.headers, json={"version": own["version"]}
    )
    assert self_.json()["detail"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    own = ok(
        await client.post(
            f"{own_url}/approve", headers=people["buyer2"].headers, json={"version": own["version"]}
        )
    )
    missing = await client.post(
        f"{own_url}/convert", headers=buyer.headers, json={"version": own["version"]}
    )
    assert missing.status_code == 400 and missing.json()["detail"]["code"] == "SUPPLIER_REQUIRED"
    line_id = own["lines"][0]["id"]
    no_price = await client.post(
        f"{own_url}/convert",
        headers=buyer.headers,
        json={"version": own["version"], "supplier_overrides": {line_id: s1["id"]}},
    )
    assert no_price.json()["detail"]["code"] == "PRICE_UNKNOWN"  # never invented


# ── Purchase orders ──────────────────────────────────────────────────────────


async def test_po_lifecycle_and_status_history(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    buyer, buyer2 = people["buyer"], people["buyer2"]
    yarn = await make_item(client, admin, sku="YRN-60")
    s = await make_supplier(client, buyer, "SUP")
    await set_supplier_item(client, buyer, s["id"], yarn["id"], "200")

    po = await make_po(client, buyer, s["id"], [(yarn["id"], "50")])
    assert po["status"] == "draft" and po["total_amount"] == "10000.00"
    assert po["lines"][0]["unit_price"] == "200.0000"  # from the catalogue
    assert set(po["allowed_actions"]) == {"edit", "submit", "cancel"}
    po = ok(
        await client.patch(
            f"{PO_URL}/{po['id']}",
            headers=buyer.headers,
            json={"version": po["version"], "lines": [{"item_id": yarn["id"], "quantity": "60"}]},
        )
    )
    assert po["total_amount"] == "12000.00"

    po = await po_action(client, buyer, po, "submit")
    assert po["status"] == "pending_approval" and "approve" not in po["allowed_actions"]
    own = await po_action(client, buyer, po, "approve", expect=403)
    assert own["detail"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    await po_action(client, buyer2, po, "reject", expect=400)  # needs a comment
    po = await po_action(client, buyer2, po, "reject", comment="Get a second quote")
    assert po["status"] == "draft"
    edit_later = await client.patch(
        f"{PO_URL}/{po['id']}", headers=buyer.headers, json={"version": po["version"] - 1}
    )
    assert edit_later.json()["detail"]["code"] == "VERSION_CONFLICT"

    po = await po_action(client, buyer, po, "submit")
    view = ok(await client.get(f"{PO_URL}/{po['id']}", headers=buyer2.headers))
    assert {"approve", "reject"} <= set(view["allowed_actions"])
    po = await po_action(client, buyer2, po, "approve", comment="OK")
    assert po["approval"]["approved_by"] == buyer2.user_id
    stores = people["stores"]
    await po_action(client, stores, po, "mark-ordered", expect=403)
    po = await po_action(client, buyer, po, "mark-ordered")
    assert po["status"] == "ordered" and po["order_date"] == iso(today())
    assert po["lines"][0]["promised_date"] == po["lines"][0]["expected_date"]
    again = await po_action(client, buyer, po, "mark-ordered", expect=409)
    assert again["detail"]["code"] == "INVALID_TRANSITION"

    history = ok(await client.get(f"{PO_URL}/{po['id']}/history", headers=stores.headers))
    assert [(h["from_status"], h["to_status"]) for h in history] == [
        (None, "draft"),
        ("draft", "pending_approval"),
        ("pending_approval", "draft"),
        ("draft", "pending_approval"),
        ("pending_approval", "approved"),
        ("approved", "ordered"),
    ]
    assert history[2]["comment"] == "Rejected: Get a second quote"

    await po_action(client, buyer, po, "cancel", expect=400)  # reason required
    po = await po_action(client, buyer, po, "cancel", comment="Supplier can't deliver")
    assert po["status"] == "cancelled" and po["lines"][0]["qty_cancelled"] == "60.0000"
    assert po["lines"][0]["qty_open"] == "0.0000" and po["allowed_actions"] == []
    audit = ok(
        await client.get(
            f"{API}/audit-logs",
            headers=admin.headers,
            params={"entity_id": po["id"], "page_size": 50},
        )
    )
    assert {"purchase_order.create", "purchase_order.approved", "purchase_order.cancelled"} <= {
        a["action"] for a in audit["items"]
    }


async def test_po_exhaustive_transition_matrix(client: AsyncClient, admin) -> None:
    """PROC-04: every allowed PO transition succeeds and every other transition
    gets 409 INVALID_TRANSITION."""
    people = await _people(client, admin)
    buyer, buyer2, stores = people["buyer"], people["buyer2"], people["stores"]
    wh = await make_warehouse(client, admin, "PO-TRANS-WH")
    item = await make_item(client, admin, sku="PO-TRANS-ITEM")
    s = await make_supplier(client, buyer, "SUP-TRANS")
    await set_supplier_item(client, buyer, s["id"], item["id"], "100")

    statuses = [
        "draft",
        "pending_approval",
        "approved",
        "ordered",
        "partially_received",
        "received",
        "cancelled",
    ]

    allowed_by_status = {
        "draft": {"submit", "cancel", "edit"},
        "pending_approval": {"approve", "reject", "cancel"},
        "approved": {"mark_ordered", "cancel"},
        "ordered": {"cancel", "receive"},
        "partially_received": {"close_short", "receive"},
        "received": set(),
        "cancelled": set(),
    }

    expected_allowed_api = {
        "draft": {"edit", "submit", "cancel"},
        "pending_approval": {"approve", "reject", "cancel"},
        "approved": {"mark_ordered", "revise_dates", "cancel"},
        "ordered": {"revise_dates", "receive", "cancel"},
        "partially_received": {"revise_dates", "receive", "close_short"},
        "received": set(),
        "cancelled": set(),
    }

    all_actions = [
        "submit",
        "approve",
        "reject",
        "mark_ordered",
        "cancel",
        "close_short",
        "edit",
        "receive",
    ]

    async def make_target_po(target_status: str) -> dict[str, Any]:
        po = await make_po(client, buyer, s["id"], [(item["id"], "100")])
        if target_status == "draft":
            return po
        if target_status == "cancelled":
            return await po_action(client, buyer, po, "cancel", comment="Cancelled draft")
        po = await po_action(client, buyer, po, "submit")
        if target_status == "pending_approval":
            return po
        po = await po_action(client, buyer2, po, "approve", comment="Approved")
        if target_status == "approved":
            return po
        po = await po_action(client, buyer, po, "mark-ordered")
        if target_status == "ordered":
            return po
        if target_status == "partially_received":
            await receive(client, stores, po, wh["id"], [(po["lines"][0]["id"], "40")])
            return ok(await client.get(f"{PO_URL}/{po['id']}", headers=buyer.headers))
        if target_status == "received":
            await receive(client, stores, po, wh["id"], [(po["lines"][0]["id"], "100")])
            return ok(await client.get(f"{PO_URL}/{po['id']}", headers=buyer.headers))
        raise ValueError(f"Unknown status: {target_status}")

    async def invoke_action(po: dict[str, Any], action: str, expect: int) -> Any:
        po_id = po["id"]
        v = po["version"]
        if action == "submit":
            res = await client.post(
                f"{PO_URL}/{po_id}/submit", headers=buyer.headers, json={"version": v}
            )
        elif action == "approve":
            res = await client.post(
                f"{PO_URL}/{po_id}/approve",
                headers=buyer2.headers,
                json={"version": v, "comment": "Approved"},
            )
        elif action == "reject":
            res = await client.post(
                f"{PO_URL}/{po_id}/reject",
                headers=buyer2.headers,
                json={"version": v, "comment": "Rejected comment"},
            )
        elif action == "mark_ordered":
            res = await client.post(
                f"{PO_URL}/{po_id}/mark-ordered", headers=buyer.headers, json={"version": v}
            )
        elif action == "cancel":
            res = await client.post(
                f"{PO_URL}/{po_id}/cancel",
                headers=buyer.headers,
                json={"version": v, "comment": "Cancelled reason"},
            )
        elif action == "close_short":
            res = await client.post(
                f"{PO_URL}/{po_id}/close-short",
                headers=buyer.headers,
                json={"version": v, "comment": "Close short reason"},
            )
        elif action == "edit":
            res = await client.patch(
                f"{PO_URL}/{po_id}",
                headers=buyer.headers,
                json={"version": v, "notes": "Updated note"},
            )
        elif action == "receive":
            line_id = po["lines"][0]["id"]
            res = await client.post(
                f"{PO_URL}/{po_id}/receipts",
                headers={**stores.headers, **key()},
                json={
                    "warehouse_id": wh["id"],
                    "lines": [
                        {
                            "po_line_id": line_id,
                            "qty_received": "10.0000",
                            "qty_accepted": "10.0000",
                        }
                    ],
                },
            )
        else:
            raise ValueError(f"Unknown action: {action}")
        assert res.status_code == expect, (
            f"Action {action} on status {po['status']}: {res.status_code} != {expect}: {res.text}"
        )
        return res.json()

    for st in statuses:
        sample_po = await make_target_po(st)
        view = ok(await client.get(f"{PO_URL}/{sample_po['id']}", headers=admin.headers))
        assert set(view["allowed_actions"]) == expected_allowed_api[st], (
            f"allowed_actions mismatch on {st}: {view['allowed_actions']}"
        )

        allowed = allowed_by_status[st]
        for action in all_actions:
            if action in allowed:
                fresh_po = await make_target_po(st)
                res = await invoke_action(
                    fresh_po, action, expect=200 if action != "receive" else 201
                )
                if action == "edit":
                    assert res["notes"] == "Updated note"
                elif action == "receive":
                    assert res["grn_number"].startswith("GRN-")
                else:
                    assert res["id"] == fresh_po["id"]
            else:
                err = await invoke_action(sample_po, action, expect=409)
                assert err["detail"]["code"] == "INVALID_TRANSITION", (
                    f"Expected INVALID_TRANSITION for {action} on {st}, got {err}"
                )


async def test_requisition_exhaustive_transition_matrix(client: AsyncClient, admin) -> None:
    """PROC-03: every allowed requisition transition succeeds and every other
    gets 409 INVALID_TRANSITION."""
    people = await _people(client, admin)
    buyer, buyer2 = people["buyer"], people["buyer2"]
    item = await make_item(client, admin, sku="REQ-TRANS-ITEM")
    s = await make_supplier(client, buyer, "SUP-REQ-TRANS")
    await set_supplier_item(client, buyer, s["id"], item["id"], "50")
    req_base = f"{API}/procurement/requisitions"

    statuses = ["draft", "submitted", "approved", "converted", "rejected", "cancelled"]

    allowed_by_status = {
        "draft": {"submit", "cancel", "edit"},
        "submitted": {"approve", "reject", "cancel"},
        "approved": {"convert", "cancel"},
        "converted": set(),
        "rejected": set(),
        "cancelled": set(),
    }

    expected_allowed_api = {
        "draft": {"edit", "submit", "cancel"},
        "submitted": {"approve", "reject", "cancel"},
        "approved": {"convert", "cancel"},
        "converted": set(),
        "rejected": set(),
        "cancelled": set(),
    }

    all_actions = ["submit", "approve", "reject", "convert", "cancel", "edit"]

    async def make_target_req(target_status: str) -> dict[str, Any]:
        body = {
            "needed_by": iso(today() + timedelta(14)),
            "notes": "Transition test",
            "lines": [
                {
                    "item_id": item["id"],
                    "quantity": "25.0000",
                    "suggested_supplier_id": s["id"],
                    "suggested_unit_price": "50.00",
                }
            ],
        }
        r = ok(await client.post(req_base, headers=buyer.headers, json=body), 201)
        if target_status == "draft":
            return r
        if target_status == "cancelled":
            return ok(
                await client.post(
                    f"{req_base}/{r['id']}/cancel",
                    headers=buyer.headers,
                    json={"version": r["version"], "comment": "cancel draft"},
                )
            )
        r = ok(
            await client.post(
                f"{req_base}/{r['id']}/submit",
                headers=buyer.headers,
                json={"version": r["version"]},
            )
        )
        if target_status == "submitted":
            return r
        if target_status == "rejected":
            return ok(
                await client.post(
                    f"{req_base}/{r['id']}/reject",
                    headers=buyer2.headers,
                    json={"version": r["version"], "comment": "Not needed"},
                )
            )
        r = ok(
            await client.post(
                f"{req_base}/{r['id']}/approve",
                headers=buyer2.headers,
                json={"version": r["version"], "comment": "Approved"},
            )
        )
        if target_status == "approved":
            return r
        if target_status == "converted":
            ok(
                await client.post(
                    f"{req_base}/{r['id']}/convert",
                    headers=buyer.headers,
                    json={"version": r["version"]},
                ),
                201,
            )
            return ok(await client.get(f"{req_base}/{r['id']}", headers=buyer.headers))
        raise ValueError(f"Unknown status: {target_status}")

    async def invoke_action(req: dict[str, Any], action: str, expect: int) -> Any:
        rid = req["id"]
        v = req["version"]
        if action == "submit":
            res = await client.post(
                f"{req_base}/{rid}/submit", headers=buyer.headers, json={"version": v}
            )
        elif action == "approve":
            res = await client.post(
                f"{req_base}/{rid}/approve",
                headers=buyer2.headers,
                json={"version": v, "comment": "Approved"},
            )
        elif action == "reject":
            res = await client.post(
                f"{req_base}/{rid}/reject",
                headers=buyer2.headers,
                json={"version": v, "comment": "Rejected"},
            )
        elif action == "convert":
            res = await client.post(
                f"{req_base}/{rid}/convert", headers=buyer.headers, json={"version": v}
            )
        elif action == "cancel":
            res = await client.post(
                f"{req_base}/{rid}/cancel",
                headers=buyer.headers,
                json={"version": v, "comment": "Cancel reason"},
            )
        elif action == "edit":
            res = await client.patch(
                f"{req_base}/{rid}",
                headers=buyer.headers,
                json={"version": v, "notes": "Edited notes"},
            )
        else:
            raise ValueError(f"Unknown action: {action}")
        assert res.status_code == expect, (
            f"Action {action} on req {req['status']}: {res.status_code} != {expect}: {res.text}"
        )
        return res.json()

    for st in statuses:
        sample_req = await make_target_req(st)
        view = ok(await client.get(f"{req_base}/{sample_req['id']}", headers=admin.headers))
        assert set(view["allowed_actions"]) == expected_allowed_api[st], (
            f"allowed_actions mismatch on {st}: {view['allowed_actions']}"
        )

        allowed = allowed_by_status[st]
        for action in all_actions:
            if action in allowed:
                fresh_req = await make_target_req(st)
                res = await invoke_action(
                    fresh_req, action, expect=200 if action != "convert" else 201
                )
                if action == "edit":
                    assert res["notes"] == "Edited notes"
                elif action == "convert":
                    assert res["requisition"]["id"] == fresh_req["id"]
                else:
                    assert res["id"] == fresh_req["id"]
            else:
                err = await invoke_action(sample_req, action, expect=409)
                assert err["detail"]["code"] == "INVALID_TRANSITION", (
                    f"Expected INVALID_TRANSITION for {action} on {st}, got {err}"
                )


async def test_approval_threshold_and_separation_of_duties(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    buyer, buyer2, owner = people["buyer"], people["buyer2"], people["owner"]
    loom = await make_item(client, admin, sku="LOOM-PART")
    s = await make_supplier(client, buyer, "BIG")
    po = await make_po(client, buyer, s["id"], [(loom["id"], "1000", "600")])  # ₹6,00,000
    assert po["total_amount"] == "600000.00"
    assert po["approval"] == {
        "threshold": "500000.00",
        "requires_high_value_approval": True,
        "approved_by": None,
        "approved_at": None,
        "comment": None,
    }
    po = await po_action(client, buyer, po, "submit")
    limit = await po_action(client, buyer2, po, "approve", expect=403)
    assert limit["detail"]["code"] == "APPROVAL_LIMIT_EXCEEDED"
    assert limit["detail"]["params"] == {"total_amount": "600000.00", "threshold": "500000.00"}
    view = ok(await client.get(f"{PO_URL}/{po['id']}", headers=buyer2.headers))
    assert "approve" not in view["allowed_actions"]
    po = await po_action(client, owner, po, "approve")
    assert po["status"] == "approved"
    await po_action(client, owner, po, "mark-ordered", expect=403)  # owners approve, buyers order

    # Self-approval only if the organisation allows it, for admins, with a reason.
    mine = await make_po(client, admin, s["id"], [(loom["id"], "1", "100")])
    mine = await po_action(client, admin, mine, "submit")
    await po_action(client, admin, mine, "approve", expect=403)
    settings = ok(await client.get(f"{API}/settings", headers=admin.headers))
    ok(
        await client.patch(
            f"{API}/settings",
            headers=admin.headers,
            json={"version": settings["version"], "allow_self_approval": True},
        )
    )
    no_reason = await po_action(client, admin, mine, "approve", expect=403)
    assert "comment" in no_reason["detail"]["message"]
    mine = await po_action(client, admin, mine, "approve", comment="Sole buyer on leave")
    assert mine["status"] == "approved"


async def test_price_is_never_invented_and_create_is_idempotent(client: AsyncClient, admin) -> None:
    buyer = (await _people(client, admin))["buyer"]
    item = await make_item(client, admin, sku="NEW-ITEM")
    s = await make_supplier(client, buyer, "NEWSUP")
    res = await make_po(client, buyer, s["id"], [(item["id"], "5")], expect=400)
    assert res["detail"]["code"] == "PRICE_UNKNOWN"
    assert res["detail"]["params"]["errors"][0]["loc"] == ["body", "lines", "0", "unit_price"]

    body = {
        "supplier_id": s["id"],
        "expected_date": iso(today() + timedelta(5)),
        "lines": [{"item_id": item["id"], "quantity": "5", "unit_price": "99.5"}],
    }
    headers = {**buyer.headers, "Idempotency-Key": "po-create-000001"}
    first = await client.post(PO_URL, headers=headers, json=body)
    second = await client.post(PO_URL, headers=headers, json=body)
    assert first.status_code == second.status_code == 201
    assert second.headers.get("idempotent-replayed") == "true"
    assert first.json()["po_number"] == second.json()["po_number"]
    assert ok(await client.get(PO_URL, headers=buyer.headers))["total"] == 1
    no_key = await client.post(PO_URL, headers=buyer.headers, json=body)
    assert no_key.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


# ── Goods receipts ───────────────────────────────────────────────────────────


async def _ordered(client: AsyncClient, admin: Session, people: dict, lines: list) -> dict:
    s = await make_supplier(client, people["buyer"], "MILL")
    return await place(client, people["buyer"], admin, s["id"], lines)


async def test_goods_receipt_partial_then_complete(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    stores = people["stores"]
    wh = await make_warehouse(client, admin, "RAW")
    yarn = await make_item(client, admin, sku="YRN-70")
    dye = await make_item(client, admin, sku="DYE-70")
    po = await _ordered(
        client, admin, people, [(yarn["id"], "100", "180"), (dye["id"], "50", "500")]
    )
    y_line, d_line = po["lines"][0]["id"], po["lines"][1]["id"]

    await receive(client, people["buyer"], po, wh["id"], [(y_line, "60")], expect=403)
    grn = await receive(client, stores, po, wh["id"], [(y_line, "60", "5", "Wet cones")])
    assert (
        grn["grn_number"].startswith(f"GRN-{grn['receipt_date'][:4]}-")
        and grn["po_number"] == po["po_number"]
    )
    gl = grn["lines"][0]
    assert (gl["qty_received"], gl["qty_accepted"], gl["qty_rejected"]) == (
        "65.0000",
        "60.0000",
        "5.0000",
    )
    assert gl["rejection_reason"] == "Wet cones" and gl["stock_transaction_id"]
    assert (await balance(client, admin, yarn["id"], wh["id"]))[
        "on_hand"
    ] == "60.0000"  # rejected not stocked
    txn = ok(
        await client.get(
            f"{API}/inventory/transactions/{gl['stock_transaction_id']}", headers=stores.headers
        )
    )
    assert (txn["txn_type"], txn["unit_cost"], txn["reference_type"]) == (
        "purchase_receipt",
        "180.0000",
        "goods_receipt",
    )
    po = ok(await client.get(f"{PO_URL}/{po['id']}", headers=stores.headers))
    assert po["status"] == "partially_received"
    assert (po["lines"][0]["qty_received"], po["lines"][0]["qty_open"]) == ("65.0000", "40.0000")
    assert set(po["allowed_actions"]) >= {"receive"}

    await receive(client, stores, po, wh["id"], [(y_line, "40"), (d_line, "50")])
    po = ok(await client.get(f"{PO_URL}/{po['id']}", headers=stores.headers))
    assert po["status"] == "received" and all(ln["qty_open"] == "0.0000" for ln in po["lines"])
    assert (await balance(client, admin, yarn["id"], wh["id"]))["on_hand"] == "100.0000"
    assert (await balance(client, admin, dye["id"], wh["id"]))["on_hand"] == "50.0000"
    closed = await receive(client, stores, po, wh["id"], [(y_line, "1")], expect=409)
    assert closed["detail"]["code"] == "INVALID_TRANSITION"

    receipts = ok(
        await client.get(
            f"{API}/procurement/receipts", headers=stores.headers, params={"po_id": po["id"]}
        )
    )
    assert receipts["total"] == 2
    rev = await client.post(
        f"{API}/inventory/transactions/{gl['stock_transaction_id']}/reverse", headers=admin.headers
    )
    assert rev.json()["detail"]["code"] == "NOT_REVERSIBLE"
    history = ok(await client.get(f"{PO_URL}/{po['id']}/history", headers=stores.headers))
    assert [h["to_status"] for h in history][-2:] == ["partially_received", "received"]


async def test_receipt_is_all_or_nothing_and_idempotent(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    stores = people["stores"]
    wh = await make_warehouse(client, admin, "RAW")
    a = await make_item(client, admin, sku="A-1")
    b = await make_item(client, admin, sku="B-1")
    po = await _ordered(client, admin, people, [(a["id"], "100", "10"), (b["id"], "100", "10")])
    la, lb = po["lines"][0]["id"], po["lines"][1]["id"]

    over = await receive(client, stores, po, wh["id"], [(la, "50"), (lb, "100.0001")], expect=409)
    assert over["detail"]["code"] == "OVER_RECEIPT"
    assert over["detail"]["params"]["max_acceptable"] == "100.0000"
    assert await balance(client, admin, a["id"], wh["id"]) is None  # nothing posted
    assert (
        ok(await client.get(f"{PO_URL}/{po['id']}", headers=stores.headers))["status"] == "ordered"
    )

    future = await receive(
        client,
        stores,
        po,
        wh["id"],
        [(la, "1")],
        receipt_date=iso(today() + timedelta(1)),
        expect=400,
    )
    assert future["detail"]["code"] == "VALIDATION_ERROR"
    for line in (
        {
            "po_line_id": la,
            "qty_received": "5",
            "qty_accepted": "3",
            "qty_rejected": "2",
        },  # no reason
        {"po_line_id": la, "qty_received": "5", "qty_accepted": "3"},  # 5 ≠ 3 + 0
    ):
        res = await client.post(
            f"{PO_URL}/{po['id']}/receipts",
            headers={**stores.headers, **key()},
            json={"warehouse_id": wh["id"], "lines": [line]},
        )
        assert res.status_code == 400

    headers = {"Idempotency-Key": "grn-retry-00001"}
    first = await receive(client, stores, po, wh["id"], [(la, "30")], headers=headers)
    second = await receive(client, stores, po, wh["id"], [(la, "30")], headers=headers)
    assert first["grn_number"] == second["grn_number"]
    assert (await balance(client, admin, a["id"], wh["id"]))["on_hand"] == "30.0000"

    settings = ok(await client.get(f"{API}/settings", headers=admin.headers))
    ok(
        await client.patch(
            f"{API}/settings",
            headers=admin.headers,
            json={"version": settings["version"], "over_receipt_tolerance_pct": "5"},
        )
    )
    over = await receive(client, stores, po, wh["id"], [(lb, "105.0001")], expect=409)
    assert over["detail"]["params"]["max_acceptable"] == "105.0000"
    await receive(client, stores, po, wh["id"], [(lb, "105")])
    po = ok(await client.get(f"{PO_URL}/{po['id']}", headers=stores.headers))
    assert po["lines"][1]["qty_accepted"] == "105.0000" and po["lines"][1]["qty_open"] == "0.0000"


RECEIPT_PROBES = {  # everything one receipt writes
    "receipts": "SELECT count(*) FROM goods_receipts",
    "receipt_lines": "SELECT count(*) FROM goods_receipt_lines",
    "ledger_rows": "SELECT count(*) FROM stock_transactions",
    "deliveries_received": (
        "SELECT count(*) FROM supplier_deliveries WHERE first_receipt_date IS NOT NULL"
    ),
    "po_status_changes": "SELECT count(*) FROM po_status_history",
    "audit_rows": "SELECT count(*) FROM audit_logs",
    "idempotency_keys": "SELECT count(*) FROM idempotency_keys",
    "numbers_issued": "SELECT coalesce(sum(last_value), 0) FROM document_sequences",
}


async def test_receipt_fault_after_posting_leaves_nothing_behind(
    admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PROC-06 fault injection: the last step of a receipt (the overdue re-check) runs after
    stock, GRN, PO status, delivery record, audit and document number are written. Making it
    crash must roll every one of them back, and the same Idempotency-Key must then work."""
    async with make_client(raise_app_exceptions=False) as c:
        people = await _people(c, admin)
        stores = people["stores"]
        wh = await make_warehouse(c, admin, "RAW")
        item = await make_item(c, admin, sku="FAULT-1")
        po = await _ordered(c, admin, people, [(item["id"], "100", "10")])
        line = po["lines"][0]["id"]

        def counts() -> dict[str, int]:
            with owner_conn() as conn:
                conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
                return {n: conn.execute(sql).fetchone()[0] for n, sql in RECEIPT_PROBES.items()}

        before = counts()
        inside: dict[str, int] = {}

        async def crash(db: Any, *_args: Any, **_kwargs: Any) -> None:
            # Prove the fault lands after the writes: this transaction already sees all of them.
            for name, sql in RECEIPT_PROBES.items():
                inside[name] = (await db.execute(text(sql))).scalar()
            raise RuntimeError("injected fault after the stock was posted")

        monkeypatch.setattr(receipts_module, "evaluate_po_overdue", crash)
        headers = {"Idempotency-Key": "grn-fault-000001"}
        res = await c.post(
            f"{PO_URL}/{po['id']}/receipts",
            headers={**stores.headers, **headers},
            json={
                "warehouse_id": wh["id"],
                "lines": [{"po_line_id": line, "qty_received": "40", "qty_accepted": "40"}],
            },
        )
        assert res.status_code == 500 and res.json()["detail"]["code"] == "INTERNAL_ERROR"
        assert "injected" not in res.text  # internals never reach the client
        assert all(inside[n] > before[n] for n in before), (before, inside)
        assert counts() == before  # ... and none of it survived
        assert await balance(c, admin, item["id"], wh["id"]) is None
        view = ok(await c.get(f"{PO_URL}/{po['id']}", headers=stores.headers))
        assert view["status"] == "ordered" and view["lines"][0]["qty_accepted"] == "0.0000"

        monkeypatch.undo()
        grn = await receive(c, stores, po, wh["id"], [(line, "40")], headers=headers)
        assert grn["grn_number"].endswith("-00001")  # the crashed attempt used no number
        assert (await balance(c, admin, item["id"], wh["id"]))["on_hand"] == "40.0000"
        view = ok(await c.get(f"{PO_URL}/{po['id']}", headers=stores.headers))
        assert view["status"] == "partially_received"


async def test_delivery_reliability_matches_independent_calculation(
    client: AsyncClient, admin
) -> None:
    people = await _people(client, admin)
    buyer, stores = people["buyer"], people["stores"]
    wh = await make_warehouse(client, admin, "RAW")
    item = await make_item(client, admin, sku="REL-1")
    s = await make_supplier(client, buyer, "RELIABLE")
    offsets = [-5, -2, 0, 3, -1, -10]  # promised date relative to today; receipts arrive today
    for off in offsets:
        po = await place(
            client, buyer, admin, s["id"], [(item["id"], "100", "10")], today() + timedelta(off)
        )
        await receive(client, stores, po, wh["id"], [(po["lines"][0]["id"], "100")])
    # One more: partly rejected, then closed short.
    po = await place(client, buyer, admin, s["id"], [(item["id"], "100", "10")], today())
    await receive(client, stores, po, wh["id"], [(po["lines"][0]["id"], "60", "10", "Torn bags")])
    po = ok(await client.get(f"{PO_URL}/{po['id']}", headers=buyer.headers))
    await po_action(client, buyer, po, "close-short", comment="Rest not needed")

    perf = ok(await client.get(f"{API}/suppliers/{s['id']}/performance", headers=buyer.headers))
    lateness = [max(0, -off) for off in offsets] + [0]
    assert perf["deliveries"] == 7 and perf["sufficient_data"] is True
    assert Decimal(perf["on_time_rate"]) == round(
        Decimal(sum(1 for x in lateness if x == 0)) / 7, 4
    )
    assert Decimal(perf["median_lateness_days"]) == Decimal(str(statistics.median(lateness)))
    p90 = statistics.quantiles(lateness, n=10, method="inclusive")[8]
    assert Decimal(perf["p90_lateness_days"]) == round(Decimal(str(p90)), 4)
    assert perf["fill_rate"] == f"{Decimal(660) / Decimal(700):.4f}"
    assert perf["rejected_share"] == f"{Decimal(10) / Decimal(670):.4f}"
    assert perf["open_lines"] == 0

    sparse = await make_supplier(client, buyer, "NEWBIE")
    perf = ok(
        await client.get(f"{API}/suppliers/{sparse['id']}/performance", headers=buyer.headers)
    )
    assert (
        perf["deliveries"] == 0
        and perf["sufficient_data"] is False
        and perf["on_time_rate"] is None
    )


async def test_overdue_alert_date_revision_and_short_close(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    buyer, stores = people["buyer"], people["stores"]
    wh = await make_warehouse(client, admin, "RAW")
    item = await make_item(client, admin, sku="LATE-1")
    s = await make_supplier(client, buyer, "SLOW")
    po = await place(
        client, buyer, admin, s["id"], [(item["id"], "100", "10")], today() - timedelta(3)
    )
    alerts = ok(
        await client.get(f"{API}/alerts", headers=buyer.headers, params={"rule": "PO_OVERDUE"})
    )["items"]
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["severity"] == "warning" and alert["ref_id"] == po["id"]
    assert alert["evidence"]["lines"][0]["days_overdue"] == 3
    assert alert["title"] == f"{po['po_number']} is 3 days overdue"
    overdue = ok(await client.get(PO_URL, headers=buyer.headers, params={"overdue": True}))
    assert [p["id"] for p in overdue["items"]] == [po["id"]] and overdue["items"][0]["is_overdue"]

    line_url = f"{PO_URL}/{po['id']}/lines/{po['lines'][0]['id']}/expected-date"
    po = ok(
        await client.patch(
            line_url,
            headers=buyer.headers,
            json={
                "version": po["version"],
                "expected_date": iso(today() + timedelta(5)),
                "comment": "Truck strike",
            },
        )
    )
    assert po["lines"][0]["promised_date"] == iso(today() - timedelta(3))  # promise unchanged
    assert (
        ok(await client.get(f"{API}/alerts", headers=buyer.headers, params={"rule": "PO_OVERDUE"}))[
            "total"
        ]
        == 0
    )
    po = ok(
        await client.patch(
            line_url,
            headers=buyer.headers,
            json={"version": po["version"], "expected_date": iso(today() - timedelta(10))},
        )
    )
    alerts = ok(
        await client.get(f"{API}/alerts", headers=buyer.headers, params={"rule": "PO_OVERDUE"})
    )["items"]
    assert alerts[0]["severity"] == "critical"

    await receive(client, stores, po, wh["id"], [(po["lines"][0]["id"], "70")])
    po = ok(await client.get(f"{PO_URL}/{po['id']}", headers=buyer.headers))
    assert "close_short" in po["allowed_actions"]
    cancel = await po_action(client, buyer, po, "cancel", expect=409, comment="x")
    assert cancel["detail"]["code"] == "INVALID_TRANSITION"
    po = await po_action(client, buyer, po, "close-short", comment="Balance not required")
    assert po["status"] == "received" and po["short_closed"] is True
    assert po["lines"][0]["qty_cancelled"] == "30.0000" and po["lines"][0]["qty_open"] == "0.0000"
    assert (
        ok(await client.get(f"{API}/alerts", headers=buyer.headers, params={"rule": "PO_OVERDUE"}))[
            "total"
        ]
        == 0
    )


async def test_production_requirements_net_of_open_purchase_orders(
    client: AsyncClient, admin
) -> None:
    people = await _people(client, admin)
    wh = await make_warehouse(client, admin, "MAIN")
    shirt = await make_item(client, admin, sku="SHIRT", item_type="finished_good", uom="pcs")
    cot = await make_item(client, admin, sku="COT")
    await stock_in(client, admin, cot["id"], wh["id"], "400")
    await make_bom(client, admin, shirt["id"], [(cot["id"], "15", "0")])
    line = await make_line(client, admin)
    start = today() + timedelta(20)
    order = await make_order(
        client,
        admin,
        shirt["id"],
        line["id"],
        wh["id"],
        "60",
        start=iso(start),
        end=iso(start + timedelta(3)),
    )
    order = await order_action(client, admin, order, "release")
    s = await make_supplier(client, people["buyer"], "COTSUP")
    await place(
        client, people["buyer"], admin, s["id"], [(cot["id"], "300", "100")], start - timedelta(5)
    )
    await place(
        client, people["buyer"], admin, s["id"], [(cot["id"], "1000", "100")], start + timedelta(5)
    )
    draft = await make_po(client, people["buyer"], s["id"], [(cot["id"], "999", "100")])
    assert draft["status"] == "draft"  # drafts aren't counted

    req = ok(
        await client.get(
            f"{API}/production/orders/{order['id']}/requirements", headers=admin.headers
        )
    )
    ln = req["lines"][0]
    assert (ln["still_needed"], ln["reserved_qty"], ln["shortfall_now"]) == (
        "900.0000",
        "400.0000",
        "500.0000",
    )
    assert (ln["scheduled_receipts"], ln["net_requirement"]) == ("300.0000", "200.0000")
    assert req["receipts_counted_until"] == iso(start) and req["fully_covered"] is False
    assert any("Scheduled receipts" in n for n in req["notes"])


async def test_procurement_is_tenant_scoped(client: AsyncClient, admin, other_admin) -> None:
    people = await _people(client, admin)
    item = await make_item(client, admin)
    s = await make_supplier(client, people["buyer"], "MINE")
    po = await make_po(client, people["buyer"], s["id"], [(item["id"], "1", "1")])
    for url in (
        f"{API}/suppliers/{s['id']}",
        f"{PO_URL}/{po['id']}",
        f"{PO_URL}/{po['id']}/history",
        f"{API}/suppliers/{s['id']}/performance",
    ):
        assert (await client.get(url, headers=other_admin.headers)).status_code == 404
    res = await make_po(client, other_admin, s["id"], [(item["id"], "1", "1")], expect=404)
    assert res["detail"]["code"] == "NOT_FOUND"
    await po_action(client, other_admin, po, "submit", expect=404)
    for url in (
        f"{API}/suppliers",
        PO_URL,
        f"{API}/procurement/receipts",
        f"{API}/procurement/quotations",
    ):
        assert ok(await client.get(url, headers=other_admin.headers))["total"] == 0


async def test_overdue_check_job_raises_alerts_as_days_pass(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    item = await make_item(client, admin, sku="JOB-1")
    s = await make_supplier(client, people["buyer"], "JOBSUP")
    po = await place(client, people["buyer"], admin, s["id"], [(item["id"], "10", "10")])
    assert ok(await client.get(f"{API}/alerts", headers=admin.headers))["total"] == 0

    # Time passes: the expected date is now behind us, with nothing posted in between.
    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        conn.execute(
            "UPDATE purchase_order_lines SET expected_date = %s WHERE po_id = %s",
            (today() - timedelta(2), po["id"]),
        )
    org_id = uuid.UUID(admin.org_id)
    async with SessionLocal() as db:
        await set_tenant(db, org_id)
        job = await jobs.enqueue(db, "alerts.po_overdue", {}, org_id=org_id)
        await db.commit()
    assert await jobs.run_once("test") == job.id
    with owner_conn() as conn:
        status, result = conn.execute(
            "SELECT status, result FROM jobs WHERE id = %s", (job.id,)
        ).fetchone()
    assert status == "succeeded" and result["overdue"] == 1
    alerts = ok(await client.get(f"{API}/alerts", headers=admin.headers))["items"]
    assert [a["rule"] for a in alerts] == ["PO_OVERDUE"]
    assert alerts[0]["evidence"]["lines"][0]["days_overdue"] == 2


async def test_requisition_edit_reject_and_cancel(client: AsyncClient, admin) -> None:
    people = await _people(client, admin)
    stores, buyer = people["stores"], people["buyer"]
    item = await make_item(client, admin, sku="REQ-1")
    base = f"{API}/procurement/requisitions"
    pr = ok(
        await client.post(
            base, headers=stores.headers, json={"lines": [{"item_id": item["id"], "quantity": "5"}]}
        ),
        201,
    )
    url = f"{base}/{pr['id']}"
    not_mine = await client.patch(url, headers=buyer.headers, json={"version": 1, "notes": "x"})
    assert not_mine.json()["detail"]["code"] == "NOT_REQUESTER"
    pr = ok(
        await client.patch(
            url,
            headers=stores.headers,
            json={
                "version": 1,
                "needed_by": iso(today() + timedelta(9)),
                "lines": [{"item_id": item["id"], "quantity": "8"}],
            },
        )
    )
    assert pr["lines"][0]["quantity"] == "8.0000" and pr["needed_by"] == iso(today() + timedelta(9))
    pr = ok(
        await client.post(f"{url}/submit", headers=stores.headers, json={"version": pr["version"]})
    )
    edit = await client.patch(
        url, headers=stores.headers, json={"version": pr["version"], "notes": "late"}
    )
    assert edit.json()["detail"]["code"] == "INVALID_TRANSITION"
    pr = ok(
        await client.post(
            f"{url}/reject",
            headers=buyer.headers,
            json={"version": pr["version"], "comment": "Use stock in B"},
        )
    )
    assert pr["status"] == "rejected" and pr["decision_comment"] == "Use stock in B"
    late = await client.post(
        f"{url}/cancel", headers=stores.headers, json={"version": pr["version"]}
    )
    assert late.json()["detail"]["code"] == "INVALID_TRANSITION"

    second = ok(
        await client.post(
            base, headers=stores.headers, json={"lines": [{"item_id": item["id"], "quantity": "1"}]}
        ),
        201,
    )
    owner = people["owner"]  # can read, can't cancel someone else's
    denied = await client.post(
        f"{base}/{second['id']}/cancel", headers=owner.headers, json={"version": 1}
    )
    assert denied.status_code == 403
    cancelled = ok(
        await client.post(
            f"{base}/{second['id']}/cancel", headers=stores.headers, json={"version": 1}
        )
    )
    assert cancelled["status"] == "cancelled" and cancelled["allowed_actions"] == []
    mine = ok(
        await client.get(base, headers=stores.headers, params={"mine": True, "status": "cancelled"})
    )
    assert [p["id"] for p in mine["items"]] == [second["id"]]
    assert (await client.get(f"{base}/{second['id']}", headers=owner.headers)).status_code == 200


async def test_quotation_edit_reject_and_list(client: AsyncClient, admin) -> None:
    buyer = (await _people(client, admin))["buyer"]
    item = await make_item(client, admin, sku="QT-1")
    s = await make_supplier(client, buyer, "QTS")
    base = f"{API}/procurement/quotations"
    q = ok(
        await client.post(
            base,
            headers=buyer.headers,
            json={
                "supplier_id": s["id"],
                "supplier_reference": "Q/77",
                "quote_date": iso(today()),
                "valid_until": iso(today() + timedelta(10)),
                "lines": [{"item_id": item["id"], "quantity": "10", "unit_price": "12.5"}],
            },
        ),
        201,
    )
    assert q["number"].startswith(f"QT-{today().year}-") and q["total_amount"] == "125.00"
    bad = await client.patch(
        f"{base}/{q['id']}",
        headers=buyer.headers,
        json={"version": 1, "valid_until": iso(today() - timedelta(1))},
    )
    assert bad.status_code == 400
    q = ok(
        await client.patch(
            f"{base}/{q['id']}",
            headers=buyer.headers,
            json={"version": 1, "valid_until": iso(today() + timedelta(20))},
        )
    )
    assert q["valid_until"] == iso(today() + timedelta(20)) and q["version"] == 2
    q = ok(
        await client.post(
            f"{base}/{q['id']}/reject",
            headers=buyer.headers,
            json={"version": 2, "comment": "Too dear"},
        )
    )
    assert q["status"] == "rejected" and "Too dear" in q["notes"]
    decided = await client.post(
        f"{base}/{q['id']}/accept", headers=buyer.headers, json={"version": 3}
    )
    assert decided.json()["detail"]["code"] == "QUOTATION_DECIDED"
    listed = ok(
        await client.get(
            base, headers=buyer.headers, params={"item_id": item["id"], "status": "rejected"}
        )
    )
    assert listed["total"] == 1
    cmp_ = ok(
        await client.get(
            f"{base}/compare", headers=buyer.headers, params={"item_id": item["id"], "ids": q["id"]}
        )
    )
    assert cmp_["best_quotation_id"] is None and cmp_["rows"][0]["rank"] is None
    too_many = await client.get(
        f"{base}/compare",
        headers=buyer.headers,
        params={"item_id": item["id"], "ids": [str(uuid.uuid4()) for _ in range(6)]},
    )
    assert too_many.status_code == 400
    shown = ok(await client.get(f"{base}/{q['id']}", headers=buyer.headers))
    assert shown["supplier_reference"] == "Q/77"
