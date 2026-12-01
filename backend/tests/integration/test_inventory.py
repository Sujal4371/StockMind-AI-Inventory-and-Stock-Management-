"""Inventory module: items, units, warehouses, the stock ledger, alerts, CSV and dashboard
(Phase 1 acceptance criteria INV-01 … INV-12)."""

from __future__ import annotations

import asyncio
import csv
import io
from decimal import Decimal

import psycopg
import pytest
from httpx import AsyncClient

from tests.conftest import (
    APP_ROLE,
    APP_ROLE_PASSWORD,
    OWNER_BASE,
    TEST_DB,
    create_user,
    make_client,
    owner_conn,
)
from tests.factories import (
    API,
    balance,
    key,
    make_item,
    make_warehouse,
    ok,
    post_move,
    set_policy,
    stock_in,
    uom_id,
)

# ── Master data ──────────────────────────────────────────────────────────────


async def test_item_crud_and_sku_uniqueness(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin, sku=" yarn-30s-ctn ", name="Cotton yarn 30s")
    assert item["sku"] == "YARN-30S-CTN"
    assert item["base_uom"]["code"] == "kg"
    assert item["standard_cost"] == "100.0000"
    assert item["data_source"] == "manual"

    dup = await client.post(
        f"{API}/items",
        headers=admin.headers,
        json={
            "sku": "YARN-30S-CTN",
            "name": "Again",
            "item_type": "raw_material",
            "base_uom_id": item["base_uom"]["id"],
        },
    )
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "DUPLICATE_SKU"

    bad = await client.post(
        f"{API}/items",
        headers=admin.headers,
        json={"sku": "bad sku!", "name": "x", "item_type": "raw_material", "base_uom_id": "x"},
    )
    assert bad.status_code == 400

    upd = ok(
        await client.patch(
            f"{API}/items/{item['id']}",
            headers=admin.headers,
            json={"version": 1, "name": "Cotton yarn 30s combed", "standard_cost": "212.5"},
        )
    )
    assert upd["version"] == 2 and upd["standard_cost"] == "212.5000"
    stale = await client.patch(
        f"{API}/items/{item['id']}", headers=admin.headers, json={"version": 1, "name": "x"}
    )
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "VERSION_CONFLICT"

    page = ok(await client.get(f"{API}/items", headers=admin.headers, params={"q": "combed"}))
    assert page["total"] == 1 and page["items"][0]["id"] == item["id"]

    # Base unit is locked once stock has moved.
    wh = await make_warehouse(client, admin, "MAIN")
    await stock_in(client, admin, item["id"], wh["id"], "5")
    locked = await client.patch(
        f"{API}/items/{item['id']}",
        headers=admin.headers,
        json={"version": 2, "base_uom_id": await uom_id(client, admin, "g")},
    )
    assert locked.status_code == 409 and locked.json()["detail"]["code"] == "BASE_UOM_LOCKED"


async def test_categories_are_at_most_three_levels(client: AsyncClient, admin) -> None:
    parent = None
    for name in ("Yarn", "Cotton", "Combed"):
        cat = ok(
            await client.post(
                f"{API}/categories",
                headers=admin.headers,
                json={"name": name, "parent_id": parent},
            ),
            201,
        )
        parent = cat["id"]
    assert cat["path"] == "Yarn / Cotton / Combed" and cat["depth"] == 3
    deep = await client.post(
        f"{API}/categories", headers=admin.headers, json={"name": "Too deep", "parent_id": parent}
    )
    assert deep.status_code == 400
    dup = await client.post(f"{API}/categories", headers=admin.headers, json={"name": "yarn"})
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "DUPLICATE_NAME"


async def test_unit_conversion_bags_to_kg(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin, sku="DYE-RED")
    wh = await make_warehouse(client, admin, "DYES")
    bag = await uom_id(client, admin, "bag")

    no_conv = await post_move(
        client, admin, "adjustment_in", item["id"], wh["id"], "2", expect=400, uom_id=bag
    )
    assert no_conv["detail"]["code"] == "UNKNOWN_UOM_CONVERSION"

    ok(
        await client.put(
            f"{API}/items/{item['id']}/uom-conversions",
            headers=admin.headers,
            json={"uom_id": bag, "factor_to_base": "25"},
        )
    )
    posted = await post_move(client, admin, "adjustment_in", item["id"], wh["id"], "3", uom_id=bag)
    assert posted["transactions"][0]["quantity"] == "75.0000"
    assert (await balance(client, admin, item["id"], wh["id"]))["on_hand"] == "75.0000"


# ── Ledger ───────────────────────────────────────────────────────────────────


async def test_stock_in_and_out_reconcile_with_ledger(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin, sku="GREIGE-60")
    wh = await make_warehouse(client, admin, "MAIN")
    await post_move(client, admin, "opening_balance", item["id"], wh["id"], "100")
    await post_move(client, admin, "issue", item["id"], wh["id"], "30.5")
    await post_move(client, admin, "adjustment_in", item["id"], wh["id"], "4", reason_code="found")
    await post_move(client, admin, "scrap", item["id"], wh["id"], "1.25")

    bal = await balance(client, admin, item["id"], wh["id"])
    assert bal["on_hand"] == "72.2500" and bal["available"] == "72.2500"

    txns = ok(
        await client.get(
            f"{API}/inventory/transactions",
            headers=admin.headers,
            params={"item_id": item["id"], "sort": "occurred_at"},
        )
    )
    assert txns["total"] == 4
    signed = sum(Decimal(t["quantity"]) * t["direction"] for t in txns["items"])
    assert signed == Decimal(bal["on_hand"])
    assert txns["items"][-1]["balance_after"] == bal["on_hand"]


async def test_insufficient_stock_is_rejected_and_db_forbids_negative(
    client: AsyncClient, admin
) -> None:
    item = await make_item(client, admin, sku="BTN-12")
    wh = await make_warehouse(client, admin, "MAIN")
    await stock_in(client, admin, item["id"], wh["id"], "10")
    res = await post_move(client, admin, "issue", item["id"], wh["id"], "10.0001", expect=409)
    detail = res["detail"]
    assert detail["code"] == "INSUFFICIENT_STOCK"
    assert detail["params"]["available"] == "10.0000"
    assert detail["params"]["requested"] == "10.0001"
    assert (await balance(client, admin, item["id"], wh["id"]))["on_hand"] == "10.0000"

    # Even the table owner can't write a negative balance: the CHECK constraint stops it.
    with owner_conn() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        conn.execute("UPDATE inventory_balances SET on_hand = -1")


async def test_ledger_is_append_only(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin)
    wh = await make_warehouse(client, admin)
    await stock_in(client, admin, item["id"], wh["id"], "1")

    app_url = f"postgresql://{APP_ROLE}:{APP_ROLE_PASSWORD}@{OWNER_BASE.split('@', 1)[1]}/{TEST_DB}"
    with psycopg.connect(app_url, autocommit=True) as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        for sql in ("UPDATE stock_transactions SET quantity = 2", "DELETE FROM stock_transactions"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql)
    with owner_conn() as conn:  # the owner is subject to RLS too (FORCE), so set the tenant
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        for sql in ("UPDATE stock_transactions SET quantity = 2", "DELETE FROM stock_transactions"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(sql)


async def test_opening_balance_only_once(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin)
    wh = await make_warehouse(client, admin)
    await post_move(client, admin, "opening_balance", item["id"], wh["id"], "10")
    again = await post_move(client, admin, "opening_balance", item["id"], wh["id"], "5", expect=409)
    assert again["detail"]["code"] == "OPENING_BALANCE_EXISTS"


async def test_concurrent_issues_never_oversell(admin) -> None:
    async with make_client() as c:
        item = await make_item(c, admin, sku="CONC-1")
        wh = await make_warehouse(c, admin, "MAIN")
        await stock_in(c, admin, item["id"], wh["id"], "30")

        async def issue() -> int:
            res = await c.post(
                f"{API}/inventory/transactions",
                headers={**admin.headers, **key()},
                json={
                    "type": "issue",
                    "item_id": item["id"],
                    "warehouse_id": wh["id"],
                    "quantity": "1",
                },
            )
            return res.status_code

        codes = await asyncio.gather(*(issue() for _ in range(50)))
        assert codes.count(201) == 30 and codes.count(409) == 20, codes
        bal = await balance(c, admin, item["id"], wh["id"])
        assert bal["on_hand"] == "0.0000"
        txns = ok(
            await c.get(
                f"{API}/inventory/transactions",
                headers=admin.headers,
                params={"item_id": item["id"], "txn_type": "issue", "page_size": 100},
            )
        )
        assert txns["total"] == 30
        assert sorted(t["balance_after"] for t in txns["items"]) == sorted(
            f"{n}.0000" for n in range(30)
        )


async def test_transfer_and_its_reversal(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin)
    a = await make_warehouse(client, admin, "A")
    b = await make_warehouse(client, admin, "B")
    await stock_in(client, admin, item["id"], a["id"], "50")
    posted = await post_move(
        client, admin, "transfer", item["id"], a["id"], "20", to_warehouse_id=b["id"]
    )
    out_leg, in_leg = posted["transactions"]
    assert out_leg["txn_type"] == "transfer_out" and in_leg["txn_type"] == "transfer_in"
    assert out_leg["transfer_group_id"] == in_leg["transfer_group_id"]
    assert (await balance(client, admin, item["id"], a["id"]))["on_hand"] == "30.0000"
    assert (await balance(client, admin, item["id"], b["id"]))["on_hand"] == "20.0000"

    same = await post_move(
        client, admin, "transfer", item["id"], a["id"], "1", expect=400, to_warehouse_id=a["id"]
    )
    assert same["detail"]["code"] == "VALIDATION_ERROR"

    rev = ok(
        await client.post(
            f"{API}/inventory/transactions/{in_leg['id']}/reverse",
            headers={**admin.headers, **key()},
            json={"notes": "Wrong warehouse"},
        ),
        201,
    )
    assert {t["txn_type"] for t in rev["transactions"]} == {"transfer_out", "transfer_in"}
    assert all(t["reason_code"] == "reversal" for t in rev["transactions"])
    assert (await balance(client, admin, item["id"], a["id"]))["on_hand"] == "50.0000"
    assert (await balance(client, admin, item["id"], b["id"]))["on_hand"] == "0.0000"

    again = await client.post(
        f"{API}/inventory/transactions/{out_leg['id']}/reverse", headers=admin.headers
    )
    assert again.status_code == 409 and again.json()["detail"]["code"] == "ALREADY_REVERSED"
    shown = ok(
        await client.get(f"{API}/inventory/transactions/{out_leg['id']}", headers=admin.headers)
    )
    assert shown["reversed_by_id"] is not None


async def test_issue_reversal_restores_stock(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin)
    wh = await make_warehouse(client, admin)
    await stock_in(client, admin, item["id"], wh["id"], "10")
    issued = await post_move(client, admin, "issue", item["id"], wh["id"], "4")
    rev = ok(
        await client.post(
            f"{API}/inventory/transactions/{issued['transactions'][0]['id']}/reverse",
            headers=admin.headers,
        ),
        201,
    )
    txn = rev["transactions"][0]
    assert txn["txn_type"] == "adjustment_in" and txn["reversal_of_id"]
    assert (await balance(client, admin, item["id"], wh["id"]))["on_hand"] == "10.0000"
    reverse_reverse = await client.post(
        f"{API}/inventory/transactions/{txn['id']}/reverse", headers=admin.headers
    )
    assert reverse_reverse.json()["detail"]["code"] == "NOT_REVERSIBLE"


async def test_idempotent_movement_posting(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin)
    wh = await make_warehouse(client, admin)
    body = {
        "type": "adjustment_in",
        "item_id": item["id"],
        "warehouse_id": wh["id"],
        "quantity": "7",
        "reason_code": "found",
    }
    headers = {**admin.headers, "Idempotency-Key": "retry-key-0001"}
    first = await client.post(f"{API}/inventory/transactions", headers=headers, json=body)
    second = await client.post(f"{API}/inventory/transactions", headers=headers, json=body)
    assert first.status_code == second.status_code == 201
    assert second.headers.get("idempotent-replayed") == "true"
    assert first.json() == second.json()
    assert (await balance(client, admin, item["id"], wh["id"]))["on_hand"] == "7.0000"

    other = await client.post(
        f"{API}/inventory/transactions", headers=headers, json={**body, "quantity": "8"}
    )
    assert other.status_code == 409
    assert other.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    missing = await client.post(f"{API}/inventory/transactions", headers=admin.headers, json=body)
    assert missing.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("inventory_manager", {"issue", "adjustment_in", "transfer"}),
        ("procurement_manager", set()),
        ("production_manager", set()),
        ("business_owner", set()),
    ],
)
async def test_movement_permissions_by_role(
    client: AsyncClient, admin, role: str, allowed: set[str]
) -> None:
    item = await make_item(client, admin)
    a = await make_warehouse(client, admin, "A")
    b = await make_warehouse(client, admin, "B")
    await stock_in(client, admin, item["id"], a["id"], "100")
    user = await create_user(client, admin, role)
    for type_, extra in (
        ("issue", {}),
        ("adjustment_in", {}),
        ("transfer", {"to_warehouse_id": b["id"]}),
    ):
        expect = 201 if type_ in allowed else 403
        await post_move(client, user, type_, item["id"], a["id"], "1", expect=expect, **extra)
    # Everyone can read stock.
    assert (await client.get(f"{API}/inventory/balances", headers=user.headers)).status_code == 200


async def test_adjustments_need_a_reason(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin)
    wh = await make_warehouse(client, admin)
    for reason in (None, "reversal"):
        res = await client.post(
            f"{API}/inventory/transactions",
            headers={**admin.headers, **key()},
            json={
                "type": "adjustment_out",
                "item_id": item["id"],
                "warehouse_id": wh["id"],
                "quantity": "1",
                "reason_code": reason,
            },
        )
        assert res.status_code == 400


# ── Alerts ───────────────────────────────────────────────────────────────────


async def test_low_stock_alert_lifecycle_with_evidence(client: AsyncClient, admin) -> None:
    item = await make_item(client, admin, sku="ZIP-7")
    wh = await make_warehouse(client, admin, "MAIN")
    await stock_in(client, admin, item["id"], wh["id"], "100")
    await set_policy(client, admin, item["id"], wh["id"], reorder_level="40", safety_stock="20")
    alerts = ok(await client.get(f"{API}/alerts", headers=admin.headers))
    assert alerts["total"] == 0

    posted = await post_move(client, admin, "issue", item["id"], wh["id"], "65")
    alerts = ok(await client.get(f"{API}/alerts", headers=admin.headers))["items"]
    assert [a["rule"] for a in alerts] == ["LOW_STOCK"]
    low = alerts[0]
    assert low["severity"] == "warning" and low["status"] == "open"
    ev = low["evidence"]
    assert ev["values"]["available"] == "35.0000" and ev["values"]["reorder_level"] == "40.0000"
    assert ev["rule"] == "available <= reorder_level"
    assert ev["trigger"] == {"type": "stock_transaction", "id": posted["transactions"][0]["id"]}

    # Further issues update the same alert; below safety raises a second, critical one.
    await post_move(client, admin, "issue", item["id"], wh["id"], "20")
    alerts = ok(await client.get(f"{API}/alerts", headers=admin.headers))["items"]
    assert [a["rule"] for a in alerts] == ["BELOW_SAFETY", "LOW_STOCK"]
    assert alerts[1]["id"] == low["id"]
    assert alerts[1]["evidence"]["values"]["available"] == "15.0000"

    ack = ok(await client.post(f"{API}/alerts/{low['id']}/acknowledge", headers=admin.headers))
    assert ack["status"] == "acknowledged" and ack["acknowledged_by"] == admin.user_id

    # Restocking resolves both automatically.
    await stock_in(client, admin, item["id"], wh["id"], "100")
    assert ok(await client.get(f"{API}/alerts", headers=admin.headers))["total"] == 0
    resolved = ok(
        await client.get(f"{API}/alerts", headers=admin.headers, params={"status": "resolved"})
    )
    assert resolved["total"] == 2


# ── CSV ──────────────────────────────────────────────────────────────────────


def _csv(rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode()


HEADER = [
    "sku", "name", "item_type", "base_uom", "category", "standard_cost", "warehouse",
    "reorder_level", "safety_stock", "opening_qty",
]  # fmt: skip


async def _import(client: AsyncClient, s, data: bytes, dry_run: bool) -> tuple[int, dict]:
    res = await client.post(
        f"{API}/items/import",
        headers=s.headers,
        params={"dry_run": str(dry_run).lower()},
        files={"file": ("items.csv", data, "text/csv")},
    )
    return res.status_code, res.json()


async def test_csv_import_dry_run_then_all_or_nothing(client: AsyncClient, admin) -> None:
    wh = await make_warehouse(client, admin, "MAIN")
    good = _csv(
        [
            HEADER,
            ["YRN-40", "Yarn 40s", "raw_material", "kg", "Yarn / Cotton", "180", "MAIN",
             "50", "20", "120"],
            ["DYE-BLU", "Reactive blue", "raw_material", "kg", "Dyes", "650.5", "MAIN",
             "", "", "15.5"],
            ["SHIRT-M", "Shirt M", "finished_good", "pcs", "", "", "", "", "", ""],
        ]
    )  # fmt: skip
    code, dry = await _import(client, admin, good, dry_run=True)
    assert code == 200, dry
    assert dry["errors"] == [] and dry["items_created"] == 3
    assert dry["policies_set"] == 1 and dry["opening_balances"] == 2
    assert ok(await client.get(f"{API}/items", headers=admin.headers))["total"] == 0

    bad = _csv(
        [
            HEADER,
            ["YRN-40", "Yarn 40s", "raw_material", "kg", "", "180", "MAIN", "", "", "10"],
            ["BAD", "Bad unit", "raw_material", "furlong", "", "", "", "", "", ""],
            ["NEG", "Negative", "raw_material", "kg", "", "-5", "NOPE", "", "", "1"],
        ]
    )  # fmt: skip
    code, res = await _import(client, admin, bad, dry_run=False)
    assert code == 422 and res["detail"]["code"] == "CSV_INVALID"
    errors = res["detail"]["params"]["errors"]
    assert {(e["row"], e["column"]) for e in errors} == {
        (3, "base_uom"),
        (4, "standard_cost"),
        (4, "warehouse"),
    }
    assert ok(await client.get(f"{API}/items", headers=admin.headers))["total"] == 0

    code, done = await _import(client, admin, good, dry_run=False)
    assert code == 200 and done["items_created"] == 3
    items = ok(await client.get(f"{API}/items", headers=admin.headers))["items"]
    by_sku = {i["sku"]: i for i in items}
    assert by_sku["YRN-40"]["category_path"] == "Yarn / Cotton"
    assert by_sku["YRN-40"]["data_source"] == "import"
    assert (await balance(client, admin, by_sku["DYE-BLU"]["id"], wh["id"]))["on_hand"] == (
        "15.5000"
    )

    # Re-importing updates items, but opening stock can't be posted twice.
    code, again = await _import(client, admin, good, dry_run=True)
    assert {e["column"] for e in again["errors"]} == {"opening_qty"}
    row = ["YRN-40", "Yarn 40s combed", "raw_material", "kg", "", "185", "", "", "", ""]
    updated = _csv([HEADER, row])
    code, res = await _import(client, admin, updated, dry_run=False)
    assert code == 200 and res["items_updated"] == 1
    item = ok(await client.get(f"{API}/items/{by_sku['YRN-40']['id']}", headers=admin.headers))
    assert item["name"] == "Yarn 40s combed" and item["standard_cost"] == "185.0000"
    assert item["category_path"] == "Yarn / Cotton"  # blank keeps the current value


async def test_csv_import_header_problems_and_permissions(client: AsyncClient, admin) -> None:
    code, res = await _import(client, admin, _csv([["sku", "name"], ["A", "B"]]), dry_run=True)
    assert code == 400 and "item_type" in res["detail"]["message"]
    code, res = await _import(client, admin, _csv([[*HEADER, "colour"]]), dry_run=True)
    assert code == 400 and "colour" in res["detail"]["message"]
    owner = await create_user(client, admin, "business_owner")
    code, _ = await _import(client, owner, _csv([HEADER]), dry_run=True)
    assert code == 403


async def test_csv_export_neutralises_formulas(client: AsyncClient, admin) -> None:
    wh = await make_warehouse(client, admin, "MAIN")
    item = await make_item(client, admin, sku="EVIL-1", name='=HYPERLINK("http://x")')
    await stock_in(client, admin, item["id"], wh["id"], "3")
    for url in (
        f"{API}/items/export.csv",
        f"{API}/inventory/balances/export.csv",
        f"{API}/inventory/transactions/export.csv",
    ):
        res = await client.get(url, headers=admin.headers)
        assert res.status_code == 200, (url, res.text)
        assert res.headers["content-type"].startswith("text/csv")
        text = res.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
        names = [r[1] if "items" in url or "balances" in url else r[5] for r in rows[1:]]
        assert names == ['\'=HYPERLINK("http://x")'], (url, rows)


# ── Dashboard, tenancy ───────────────────────────────────────────────────────


async def test_dashboard_matches_sql(client: AsyncClient, admin) -> None:
    wh = await make_warehouse(client, admin, "MAIN")
    a = await make_item(client, admin, sku="A", cost="10.20")
    b = await make_item(client, admin, sku="B", cost="5")
    c = await make_item(client, admin, sku="C", cost="99")
    await stock_in(client, admin, a["id"], wh["id"], "100")  # 1020.00
    await stock_in(client, admin, b["id"], wh["id"], "2")
    await post_move(client, admin, "issue", b["id"], wh["id"], "2")  # empty, no policy
    await set_policy(client, admin, c["id"], wh["id"], reorder_level="5")  # 0 ≤ 5 → OUT
    await set_policy(client, admin, a["id"], wh["id"], reorder_level="100")  # LOW

    dash = ok(await client.get(f"{API}/inventory/dashboard", headers=admin.headers))
    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        value = conn.execute(
            "SELECT coalesce(sum(b.on_hand * i.standard_cost), 0)::numeric(18,2) "
            "FROM inventory_balances b JOIN items i ON i.id = b.item_id WHERE b.org_id = %s",
            (admin.org_id,),
        ).fetchone()[0]
    assert dash["stock_value"] == f"{value:.2f}" == "1020.00"
    assert dash["sku_count"] == 3 and dash["warehouse_count"] == 1
    assert (dash["low_stock_count"], dash["below_safety_count"], dash["out_of_stock_count"]) == (
        1,
        0,
        1,
    )
    assert len(dash["recent_movements"]) == 3

    async def skus(status: str) -> set[str]:
        page = ok(
            await client.get(
                f"{API}/inventory/balances", headers=admin.headers, params={"status": status}
            )
        )
        return {r["item"]["sku"] for r in page["items"]}

    # C has a policy, so zero stock there is "out"; B has none, so it just isn't stocked here.
    assert await skus("OUT") == {"C"}
    assert await skus("EMPTY") == {"B"}
    # Once B gets a policy, the same zero balance counts as out of stock.
    await set_policy(client, admin, b["id"], wh["id"], reorder_level="1")
    assert await skus("OUT") == {"B", "C"}


async def test_other_tenants_inventory_is_invisible(
    client: AsyncClient, admin, other_admin
) -> None:
    item = await make_item(client, admin)
    wh = await make_warehouse(client, admin)
    posted = await stock_in(client, admin, item["id"], wh["id"], "5")
    txn_id = posted["transactions"][0]["id"]
    for url in (
        f"{API}/items/{item['id']}",
        f"{API}/warehouses/{wh['id']}",
        f"{API}/inventory/transactions/{txn_id}",
    ):
        assert (await client.get(url, headers=other_admin.headers)).status_code == 404
    res = await post_move(client, other_admin, "issue", item["id"], wh["id"], "1", expect=404)
    assert res["detail"]["code"] == "NOT_FOUND"
    for url in (f"{API}/items", f"{API}/inventory/balances", f"{API}/inventory/transactions"):
        assert ok(await client.get(url, headers=other_admin.headers))["total"] == 0


async def test_rls_hides_rows_even_without_where_clause(
    client: AsyncClient, admin, other_admin
) -> None:
    await make_item(client, admin)
    await make_item(client, other_admin)
    app_url = f"postgresql://{APP_ROLE}:{APP_ROLE_PASSWORD}@{OWNER_BASE.split('@', 1)[1]}/{TEST_DB}"
    with psycopg.connect(app_url, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0  # no tenant set
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 1
        # Global units are visible to every tenant; their rows can't be changed by the app.
        assert conn.execute("SELECT count(*) FROM uoms WHERE org_id IS NULL").fetchone()[0] == 21
        assert conn.execute("UPDATE uoms SET name = 'x' WHERE org_id IS NULL").rowcount == 0


async def test_org_specific_units(client: AsyncClient, admin, other_admin) -> None:
    res = await client.post(
        f"{API}/uoms",
        headers=admin.headers,
        json={"code": "Than", "name": "Than (fabric piece)", "dimension": "length"},
    )
    created = ok(res, 201)
    assert created["code"] == "than" and created["is_global"] is False
    dup = await client.post(
        f"{API}/uoms", headers=admin.headers, json={"code": "kg", "name": "x", "dimension": "mass"}
    )
    assert dup.status_code == 409
    mine = {u["code"] for u in ok(await client.get(f"{API}/uoms", headers=admin.headers))}
    theirs = {u["code"] for u in ok(await client.get(f"{API}/uoms", headers=other_admin.headers))}
    assert "than" in mine and "than" not in theirs


async def test_warehouses_and_inactive_records(client: AsyncClient, admin) -> None:
    wh = await make_warehouse(client, admin, "main", name="Main store")
    assert wh["code"] == "MAIN"
    dup = await client.post(
        f"{API}/warehouses", headers=admin.headers, json={"code": "MAIN", "name": "x"}
    )
    assert dup.json()["detail"]["code"] == "DUPLICATE_CODE"
    item = await make_item(client, admin, sku="INACT-1")
    await stock_in(client, admin, item["id"], wh["id"], "5")

    wh = ok(
        await client.patch(
            f"{API}/warehouses/{wh['id']}",
            headers=admin.headers,
            json={"version": 1, "is_active": False, "address": "Plot 7, MIDC"},
        )
    )
    assert wh["is_active"] is False and wh["version"] == 2 and wh["address"] == "Plot 7, MIDC"
    res = await post_move(client, admin, "adjustment_in", item["id"], wh["id"], "1", expect=409)
    assert res["detail"]["code"] == "WAREHOUSE_INACTIVE"
    await post_move(client, admin, "issue", item["id"], wh["id"], "2")  # outflows still allowed
    page = ok(
        await client.get(f"{API}/warehouses", headers=admin.headers, params={"is_active": False})
    )
    assert [w["code"] for w in page["items"]] == ["MAIN"]

    other = await make_warehouse(client, admin, "SPARE")
    ok(
        await client.patch(
            f"{API}/items/{item['id']}",
            headers=admin.headers,
            json={"version": 1, "is_active": False},
        )
    )
    res = await post_move(client, admin, "adjustment_in", item["id"], other["id"], "1", expect=409)
    assert res["detail"]["code"] == "ITEM_INACTIVE"
    active = ok(await client.get(f"{API}/items", headers=admin.headers, params={"is_active": True}))
    assert active["total"] == 0
    store_mgr = await create_user(client, admin, "procurement_manager")
    denied = await client.post(
        f"{API}/warehouses", headers=store_mgr.headers, json={"code": "Z", "name": "Z"}
    )
    assert denied.status_code == 403


async def test_item_filters_and_conversions(client: AsyncClient, admin) -> None:
    cat = ok(
        await client.post(f"{API}/categories", headers=admin.headers, json={"name": "Dyes"}), 201
    )
    await make_item(client, admin, sku="D-1", name="Red", category_id=cat["id"])
    await make_item(client, admin, sku="F-1", name="Shirt", item_type="finished_good", uom="pcs")
    by_type = ok(
        await client.get(
            f"{API}/items", headers=admin.headers, params={"item_type": "finished_good"}
        )
    )
    assert [i["sku"] for i in by_type["items"]] == ["F-1"]
    by_cat = ok(
        await client.get(f"{API}/items", headers=admin.headers, params={"category_id": cat["id"]})
    )
    assert [i["category_path"] for i in by_cat["items"]] == ["Dyes"]
    by_name = ok(await client.get(f"{API}/items", headers=admin.headers, params={"sort": "name"}))
    assert [i["name"] for i in by_name["items"]] == ["Red", "Shirt"]
    cats = ok(await client.get(f"{API}/categories", headers=admin.headers))
    assert [c["path"] for c in cats] == ["Dyes"]

    item = by_type["items"][0]
    dozen = await uom_id(client, admin, "dozen")
    convs = ok(
        await client.put(
            f"{API}/items/{item['id']}/uom-conversions",
            headers=admin.headers,
            json={"uom_id": dozen, "factor_to_base": "12"},
        )
    )
    assert convs == [{"uom_id": dozen, "uom_code": "dozen", "factor_to_base": "12.000000"}]
    same = await client.put(
        f"{API}/items/{item['id']}/uom-conversions",
        headers=admin.headers,
        json={"uom_id": item["base_uom"]["id"], "factor_to_base": "1"},
    )
    assert same.status_code == 400
    listed = ok(
        await client.get(f"{API}/items/{item['id']}/uom-conversions", headers=admin.headers)
    )
    assert len(listed) == 1
    gone = await client.delete(
        f"{API}/items/{item['id']}/uom-conversions/{dozen}", headers=admin.headers
    )
    assert gone.status_code == 204
    again = await client.delete(
        f"{API}/items/{item['id']}/uom-conversions/{dozen}", headers=admin.headers
    )
    assert again.status_code == 404
