"""Route sweeps over one realistic pass through inventory, purchasing and production that
calls every mutating Phase 3 route at least once (a coverage check fails when a new route
isn't exercised yet).

- SEC-07: a hook on the HTTP client counts audit rows before and after each call, so a change
  that forgets `record_audit` fails.
- SEC-02: every request of the pass that names a record in its path is replayed by another
  organisation's admin, and every GET route with an ID is called with the first organisation's
  real IDs. All of them must answer 404.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from functools import cache
from typing import Any

from httpx import ASGITransport, AsyncClient, Request, Response

from app.main import app
from tests.conftest import Session, create_user, owner_conn
from tests.factories import (
    API,
    days_ahead,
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
    post_move,
    receive,
    set_policy,
    set_supplier_item,
    stock_in,
    uom_id,
)

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
PHASE3_PREFIXES = tuple(
    f"{API}/{p}"
    for p in (
        "items",
        "categories",
        "uoms",
        "warehouses",
        "inventory",
        "alerts",
        "suppliers",
        "procurement",
        "production",
    )
)
# Calls that succeed without changing anything, so they rightly write no audit row.
NO_AUDIT_EXPECTED = {("POST", f"{API}/auth/refresh")}


@dataclass
class Call:
    method: str
    route: str
    path: str
    params: dict[str, str]
    content: bytes
    content_type: str | None
    multipart: bool
    status: int
    audit_rows_added: int
    dry_run: bool


@cache
def _operations() -> list[tuple[str, str, re.Pattern[str]]]:
    """(method, path template, regex) from the OpenAPI spec; literal paths sort first so
    /items/import wins over /items/{item_id}."""
    ops = [
        (method.upper(), path, re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", path) + "$"))
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    ]
    return sorted(ops, key=lambda op: op[1].count("{"))


def _route(method: str, path: str) -> str | None:
    return next((t for m, t, rx in _operations() if m == method and rx.match(path)), None)


def _phase3_mutations() -> set[tuple[str, str]]:
    return {(m, t) for m, t, _ in _operations() if m in MUTATING and t.startswith(PHASE3_PREFIXES)}


class AuditRecorder:
    def __init__(self, org_id: str) -> None:
        self.org_id = org_id
        self.calls: list[Call] = []

    def _audit_rows(self) -> int:
        with owner_conn() as conn:
            conn.execute("SELECT set_config('app.org_id', %s, false)", (self.org_id,))
            return conn.execute("SELECT count(*) FROM audit_logs").fetchone()[0]

    async def before(self, request: Request) -> None:
        if request.method in MUTATING:
            request.extensions["audit_rows_before"] = self._audit_rows()

    async def after(self, response: Response) -> None:
        req = response.request
        if "audit_rows_before" not in req.extensions or not response.is_success:
            return
        if response.headers.get("Idempotent-Replayed") == "true":
            return  # a replay returns the stored response; the original call was audited
        route = _route(req.method, req.url.path)
        assert route, (req.method, req.url.path)
        multipart = (req.headers.get("content-type") or "").startswith("multipart/")
        self.calls.append(
            Call(
                method=req.method,
                route=route,
                path=req.url.path,
                params=dict(req.url.params),
                content=b"" if multipart else req.content,
                content_type=req.headers.get("content-type"),
                multipart=multipart,
                status=response.status_code,
                audit_rows_added=self._audit_rows() - req.extensions["audit_rows_before"],
                dry_run=req.url.params.get("dry_run") == "true",
            )
        )


async def _inventory(c: AsyncClient, admin: Session) -> dict[str, Any]:
    ok(
        await c.post(
            f"{API}/uoms",
            headers=admin.headers,
            json={"code": "Than", "name": "Than (fabric piece)", "dimension": "length"},
        ),
        201,
    )
    ok(await c.post(f"{API}/categories", headers=admin.headers, json={"name": "Yarn"}), 201)
    yarn = await make_item(c, admin, sku="YRN-30")
    dye = await make_item(c, admin, sku="DYE-RED")
    yarn = ok(
        await c.patch(
            f"{API}/items/{yarn['id']}",
            headers=admin.headers,
            json={"version": yarn["version"], "name": "Cotton yarn 30s"},
        )
    )
    bag = await uom_id(c, admin, "bag")
    conv = f"{API}/items/{yarn['id']}/uom-conversions"
    ok(await c.put(conv, headers=admin.headers, json={"uom_id": bag, "factor_to_base": "50"}))
    ok(await c.delete(f"{conv}/{bag}", headers=admin.headers), 204)

    wh = await make_warehouse(c, admin, "MAIN")
    ok(
        await c.patch(
            f"{API}/warehouses/{wh['id']}",
            headers=admin.headers,
            json={"version": wh["version"], "address": "Plot 7, MIDC"},
        )
    )
    await set_policy(c, admin, yarn["id"], wh["id"], reorder_level="100", safety_stock="60")
    await stock_in(c, admin, yarn["id"], wh["id"], "50")  # below both levels: alerts open
    issued = await post_move(c, admin, "issue", yarn["id"], wh["id"], "5")
    ok(
        await c.post(
            f"{API}/inventory/transactions/{issued['transactions'][0]['id']}/reverse",
            headers=admin.headers,
            json={"notes": "Issued to the wrong job"},
        ),
        201,
    )

    buf = io.StringIO()
    csv.writer(buf).writerows(
        [
            ["sku", "name", "item_type", "base_uom", "standard_cost", "warehouse", "opening_qty"],
            ["THR-1", "Sewing thread", "raw_material", "kg", "320", "MAIN", "12"],
        ]
    )
    for dry_run in ("true", "false"):
        ok(
            await c.post(
                f"{API}/items/import",
                headers=admin.headers,
                params={"dry_run": dry_run},
                files={"file": ("items.csv", buf.getvalue().encode(), "text/csv")},
            )
        )

    alerts = ok(await c.get(f"{API}/alerts", headers=admin.headers))["items"]
    assert alerts, "the policy and the low stock-in should have raised alerts"
    alert_url = f"{API}/alerts/{alerts[0]['id']}"
    assert ok(await c.post(f"{alert_url}/acknowledge", headers=admin.headers))["status"] == (
        "acknowledged"
    )
    assert ok(await c.post(f"{alert_url}/resolve", headers=admin.headers))["status"] == "resolved"
    return {"yarn": yarn, "dye": dye, "wh": wh}


async def _procurement(c: AsyncClient, admin: Session, env: dict[str, Any]) -> None:
    buyer = await create_user(c, admin, "procurement_manager")
    buyer2 = await create_user(c, admin, "procurement_manager")
    stores = await create_user(c, admin, "inventory_manager")
    yarn, dye, wh = env["yarn"]["id"], env["dye"]["id"], env["wh"]["id"]

    s = await make_supplier(c, buyer, "SWEEP")
    ok(
        await c.patch(
            f"{API}/suppliers/{s['id']}",
            headers=buyer.headers,
            json={"version": s["version"], "phone": "+91 20 5555 0101"},
        )
    )
    await set_supplier_item(c, buyer, s["id"], yarn, "180")
    await set_supplier_item(c, buyer, s["id"], dye, "500")
    ok(await c.delete(f"{API}/suppliers/{s['id']}/items/{dye}", headers=buyer.headers), 204)

    quotes = f"{API}/procurement/quotations"
    body = {
        "supplier_id": s["id"],
        "quote_date": days_ahead(0),
        "valid_until": days_ahead(10),
        "lines": [{"item_id": yarn, "quantity": "100", "unit_price": "175"}],
    }
    q1 = ok(await c.post(quotes, headers=buyer.headers, json=body), 201)
    q1 = ok(
        await c.patch(
            f"{quotes}/{q1['id']}",
            headers=buyer.headers,
            json={"version": q1["version"], "valid_until": days_ahead(20)},
        )
    )
    ok(
        await c.post(
            f"{quotes}/{q1['id']}/accept",
            headers=buyer.headers,
            json={"version": q1["version"], "update_catalogue": True},
        )
    )
    q2 = ok(await c.post(quotes, headers=buyer.headers, json=body), 201)
    ok(
        await c.post(
            f"{quotes}/{q2['id']}/reject",
            headers=buyer.headers,
            json={"version": q2["version"], "comment": "Too dear"},
        )
    )

    prs = f"{API}/procurement/requisitions"
    line = {"item_id": yarn, "quantity": "100", "suggested_supplier_id": s["id"]}
    pr = ok(await c.post(prs, headers=stores.headers, json={"lines": [line]}), 201)
    pr = ok(
        await c.patch(
            f"{prs}/{pr['id']}",
            headers=stores.headers,
            json={"version": pr["version"], "lines": [{**line, "quantity": "120"}]},
        )
    )
    pr = ok(await c.post(f"{prs}/{pr['id']}/submit", headers=stores.headers, json={"version": 2}))
    pr = ok(
        await c.post(
            f"{prs}/{pr['id']}/approve", headers=buyer.headers, json={"version": pr["version"]}
        )
    )
    ok(
        await c.post(
            f"{prs}/{pr['id']}/convert", headers=buyer.headers, json={"version": pr["version"]}
        ),
        201,
    )
    pr2 = ok(await c.post(prs, headers=stores.headers, json={"lines": [line]}), 201)
    pr2 = ok(await c.post(f"{prs}/{pr2['id']}/submit", headers=stores.headers, json={"version": 1}))
    ok(
        await c.post(
            f"{prs}/{pr2['id']}/reject",
            headers=buyer.headers,
            json={"version": pr2["version"], "comment": "Enough stock in transit"},
        )
    )
    pr3 = ok(await c.post(prs, headers=stores.headers, json={"lines": [line]}), 201)
    ok(await c.post(f"{prs}/{pr3['id']}/cancel", headers=stores.headers, json={"version": 1}))

    po = await make_po(c, buyer, s["id"], [(yarn, "100")])
    po = ok(
        await c.patch(
            f"{API}/procurement/purchase-orders/{po['id']}",
            headers=buyer.headers,
            json={"version": po["version"], "lines": [{"item_id": yarn, "quantity": "120"}]},
        )
    )
    po = await po_action(c, buyer, po, "submit")
    po = await po_action(c, buyer2, po, "reject", comment="Split the delivery")
    po = await po_action(c, buyer, po, "submit")
    po = await po_action(c, buyer2, po, "approve")
    po = await po_action(c, buyer, po, "mark-ordered")
    po = ok(
        await c.patch(
            f"{API}/procurement/purchase-orders/{po['id']}/lines/{po['lines'][0]['id']}"
            "/expected-date",
            headers=buyer.headers,
            json={
                "version": po["version"],
                "expected_date": days_ahead(25),
                "comment": "Mill asked for 4 more days",
            },
        )
    )
    await receive(c, stores, po, wh, [(po["lines"][0]["id"], "50")])
    po = ok(await c.get(f"{API}/procurement/purchase-orders/{po['id']}", headers=buyer.headers))
    await po_action(c, buyer, po, "close-short", comment="Balance not required")
    po2 = await make_po(c, buyer, s["id"], [(yarn, "10")])
    await po_action(c, buyer, po2, "cancel", comment="Raised by mistake")


async def _production(c: AsyncClient, admin: Session, env: dict[str, Any]) -> None:
    wh = env["wh"]["id"]
    line = await make_line(c, admin, "L1")
    ok(
        await c.patch(
            f"{API}/production/lines/{line['id']}",
            headers=admin.headers,
            json={"version": line["version"], "working_days": [1, 2, 3, 4, 5]},
        )
    )
    holiday = ok(
        await c.post(
            f"{API}/production/holidays",
            headers=admin.headers,
            json={"date": days_ahead(19), "name": "Diwali"},
        ),
        201,
    )
    ok(await c.delete(f"{API}/production/holidays/{holiday['id']}", headers=admin.headers), 204)

    shirt = await make_item(c, admin, sku="SHIRT-M", item_type="finished_good", uom="pcs")
    cotton = await make_item(c, admin, sku="COT-FAB")
    bom1 = await make_bom(c, admin, shirt["id"], [(cotton["id"], "2", "0")])
    await make_bom(c, admin, shirt["id"], [(cotton["id"], "2.2", "0")])  # v2 becomes active
    ok(await c.post(f"{API}/production/boms/{bom1['id']}/activate", headers=admin.headers))
    await stock_in(c, admin, cotton["id"], wh, "10")

    order = await make_order(c, admin, shirt["id"], line["id"], wh, "10", as_draft=True)
    order = await order_action(c, admin, order, "plan")
    order = ok(
        await c.patch(
            f"{API}/production/orders/{order['id']}",
            headers=admin.headers,
            json={"version": order["version"], "quantity": "12"},
        )
    )
    order = await order_action(c, admin, order, "release")  # reserves 10 of the 24 kg needed
    await stock_in(c, admin, cotton["id"], wh, "30")
    order = await order_action(c, admin, order, "reserve")  # tops up to 24
    order = await order_action(c, admin, order, "start")
    order = ok(
        await c.post(
            f"{API}/production/orders/{order['id']}/consume",
            headers={**admin.headers, **key()},
            json={"lines": [{"item_id": cotton["id"], "quantity": "4"}]},
        ),
        201,
    )["order"]
    order = (await order_action(c, admin, order, "output", expect=201, quantity="5"))["order"]
    await order_action(c, admin, order, "complete", comment="Short closed: fabric shade issue")
    other = await make_order(c, admin, shirt["id"], line["id"], wh, "5")
    await order_action(c, admin, other, "cancel", comment="Customer cancelled")


def _client(recorder: AuditRecorder | None = None) -> AsyncClient:
    hooks = {"request": [recorder.before], "response": [recorder.after]} if recorder else {}
    return AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 50003)),
        base_url="http://testserver",
        event_hooks=hooks,
    )


async def _sweep(admin: Session) -> AuditRecorder:
    recorder = AuditRecorder(admin.org_id)
    async with _client(recorder) as c:
        env = await _inventory(c, admin)
        await _procurement(c, admin, env)
        await _production(c, admin, env)
    exercised = {(call.method, call.route) for call in recorder.calls}
    assert _phase3_mutations() - exercised == set(), "add the new routes to this pass"
    return recorder


async def test_every_phase3_change_is_audited(admin: Session) -> None:
    recorder = await _sweep(admin)
    unaudited = [
        (call.method, call.route)
        for call in recorder.calls
        if call.audit_rows_added == 0
        and not call.dry_run
        and (call.method, call.route) not in NO_AUDIT_EXPECTED
    ]
    assert unaudited == []
    dry_runs = [call for call in recorder.calls if call.dry_run]
    assert dry_runs and all(call.audit_rows_added == 0 for call in dry_runs)  # wrote nothing


# Path parameter → the table its IDs come from (PO line IDs and production line IDs share a name).
ID_TABLES = {
    "alert_id": "alerts",
    "txn_id": "stock_transactions",
    "item_id": "items",
    "job_id": "jobs",
    "po_id": "purchase_orders",
    "quotation_id": "quotations",
    "grn_id": "goods_receipts",
    "requisition_id": "purchase_requisitions",
    "bom_id": "boms",
    "order_id": "production_orders",
    "supplier_id": "suppliers",
    "user_id": "users",
    "warehouse_id": "warehouses",
}


def _real_ids(org_id: str) -> dict[str, str]:
    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (org_id,))
        ids = {}
        for param, table in ID_TABLES.items():
            row = conn.execute(
                f"SELECT id FROM {table} WHERE org_id = %s ORDER BY id LIMIT 1",  # noqa: S608
                (org_id,),
            ).fetchone()
            if row:
                ids[param] = str(row[0])
    return ids


async def test_other_organisations_records_are_not_found_anywhere(
    admin: Session, other_admin: Session
) -> None:
    recorder = await _sweep(admin)
    replayed, gets_checked, leaks = set(), set(), []
    async with _client() as c:
        for call in recorder.calls:
            if "{" not in call.route or call.multipart:
                continue  # no record named in the path, or a file upload (none have IDs)
            headers = {**other_admin.headers, **key()}
            if call.content_type:
                headers["content-type"] = call.content_type
            res = await c.request(
                call.method, call.path, params=call.params, content=call.content, headers=headers
            )
            replayed.add((call.method, call.route))
            if res.status_code != 404 or res.json()["detail"]["code"] != "NOT_FOUND":
                leaks.append((call.method, call.path, res.status_code, res.text[:200]))

        ids = _real_ids(admin.org_id)
        for method, template, _ in _operations():
            if method != "GET" or "{" not in template or not template.startswith(f"{API}/"):
                continue
            param = re.search(r"\{([^}]+)\}", template).group(1)
            if param not in ids:
                continue  # e.g. no background job ran for this organisation
            path = template.replace("{" + param + "}", ids[param])
            mine = await c.get(path, headers=admin.headers)
            assert mine.status_code == 200, (path, mine.status_code, mine.text[:200])
            theirs = await c.get(path, headers=other_admin.headers)
            gets_checked.add(template)
            if theirs.status_code != 404:
                leaks.append(("GET", path, theirs.status_code, theirs.text[:200]))
    assert leaks == []

    with_ids = {(m, t) for m, t, _ in _operations() if "{" in t and t.startswith(PHASE3_PREFIXES)}
    covered = replayed | {("GET", t) for t in gets_checked}
    assert with_ids - covered == set()
