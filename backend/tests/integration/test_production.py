"""Production: lines, BOM versions, order lifecycle, reservations, backflush and
requirements (Phase 1 PROD-01 … PROD-08)."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from tests.conftest import Session, create_user, owner_conn
from tests.factories import (
    API,
    balance,
    days_ahead,
    key,
    make_bom,
    make_item,
    make_line,
    make_order,
    make_warehouse,
    ok,
    order_action,
    post_move,
    stock_in,
)


async def _setup(client: AsyncClient, s: Session, cot: str = "1000", dye: str = "50") -> dict:
    wh = await make_warehouse(client, s, "MAIN")
    shirt = await make_item(client, s, sku="SHIRT-M", item_type="finished_good", uom="pcs")
    cotton = await make_item(client, s, sku="COT-FAB")
    dye_ = await make_item(client, s, sku="DYE-IND")
    if cot != "0":
        await stock_in(client, s, cotton["id"], wh["id"], cot)
    if dye != "0":
        await stock_in(client, s, dye_["id"], wh["id"], dye)
    bom = await make_bom(
        client, s, shirt["id"], [(cotton["id"], "15", "0"), (dye_["id"], "0.5", "2")]
    )
    line = await make_line(client, s, "L1")
    return {"wh": wh, "shirt": shirt, "cot": cotton, "dye": dye_, "bom": bom, "line": line}


def _mat(order: dict[str, Any], sku: str) -> dict[str, Any]:
    return next(m for m in order["materials"] if m["item"]["sku"] == sku)


async def _reconcile(org_id: str) -> None:
    """Σ reservations on open orders == inventory_balances.reserved, per item and warehouse."""
    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (org_id,))
        mismatches = conn.execute(
            """
            SELECT b.item_id, b.warehouse_id, b.reserved, coalesce(m.total, 0)
            FROM inventory_balances b
            LEFT JOIN (
                SELECT item_id, warehouse_id, sum(reserved_qty) AS total
                FROM production_order_materials GROUP BY item_id, warehouse_id
            ) m USING (item_id, warehouse_id)
            WHERE b.reserved <> coalesce(m.total, 0)
            """
        ).fetchall()
    assert mismatches == []


# ── BOMs ─────────────────────────────────────────────────────────────────────


async def test_bom_versions_and_rules(client: AsyncClient, admin) -> None:
    env = await _setup(client, admin)
    bom1 = env["bom"]
    assert bom1["version"] == 1 and bom1["is_active"] is True
    assert [ln["qty_per_unit"] for ln in bom1["lines"]] == ["15.000000", "0.510000"]

    shirt, cot = env["shirt"]["id"], env["cot"]["id"]
    bom2 = await make_bom(client, admin, shirt, [(cot, "14", "0")])
    assert bom2["version"] == 2 and bom2["is_active"] is True
    boms = ok(
        await client.get(f"{API}/production/boms", headers=admin.headers, params={"item_id": shirt})
    )
    assert [(b["version"], b["is_active"], b["line_count"]) for b in boms["items"]] == [
        (2, True, 1),
        (1, False, 2),
    ]
    again = ok(
        await client.post(f"{API}/production/boms/{bom1['id']}/activate", headers=admin.headers)
    )
    assert again["is_active"] is True
    active = ok(
        await client.get(
            f"{API}/production/boms", headers=admin.headers, params={"active_only": True}
        )
    )
    assert [b["version"] for b in active["items"]] == [1]

    raw_bom = await make_bom(client, admin, cot, [(env["dye"]["id"], "1", "0")], expect=400)
    assert raw_bom["detail"]["code"] == "INVALID_BOM"
    self_bom = await make_bom(client, admin, shirt, [(shirt, "1", "0")], expect=400)
    assert self_bom["detail"]["code"] == "INVALID_BOM"
    await make_bom(client, admin, shirt, [(cot, "1", "0"), (cot, "2", "0")], expect=400)
    await make_bom(client, admin, shirt, [(cot, "1", "100")], expect=400)  # scrap < 100 %


async def test_lines_and_holidays(client: AsyncClient, admin) -> None:
    line = await make_line(client, admin, "WEAVE-1", capacity="250.5")
    assert line["working_days"] == [1, 2, 3, 4, 5, 6]
    dup = await client.post(
        f"{API}/production/lines",
        headers=admin.headers,
        json={"code": "weave-1", "name": "x", "capacity_units_per_day": "1"},
    )
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "DUPLICATE_CODE"
    bad = await client.patch(
        f"{API}/production/lines/{line['id']}",
        headers=admin.headers,
        json={"version": 1, "working_days": [0, 8]},
    )
    assert bad.status_code == 400
    upd = ok(
        await client.patch(
            f"{API}/production/lines/{line['id']}",
            headers=admin.headers,
            json={"version": 1, "working_days": [5, 1, 2, 3, 4]},
        )
    )
    assert upd["working_days"] == [1, 2, 3, 4, 5] and upd["version"] == 2

    h = ok(
        await client.post(
            f"{API}/production/holidays",
            headers=admin.headers,
            json={"date": days_ahead(19), "name": "Diwali"},
        ),
        201,
    )
    dup_h = await client.post(
        f"{API}/production/holidays",
        headers=admin.headers,
        json={"date": days_ahead(19), "name": "x"},
    )
    assert dup_h.json()["detail"]["code"] == "DUPLICATE_HOLIDAY"
    ok(
        await client.post(
            f"{API}/production/holidays",
            headers=admin.headers,
            json={"date": days_ahead(19), "name": "Line maintenance", "line_id": line["id"]},
        ),
        201,
    )
    listed = ok(
        await client.get(
            f"{API}/production/holidays",
            headers=admin.headers,
            params={"from": days_ahead(12), "to": days_ahead(42)},
        )
    )
    assert len(listed) == 2
    res = await client.delete(f"{API}/production/holidays/{h['id']}", headers=admin.headers)
    assert res.status_code == 204


# ── Orders: release, reservations, postings ──────────────────────────────────


async def test_release_reserves_what_is_free_and_freezes_the_bom(
    client: AsyncClient, admin
) -> None:
    env = await _setup(client, admin, cot="400", dye="100")
    order = await make_order(
        client, admin, env["shirt"]["id"], env["line"]["id"], env["wh"]["id"], "60"
    )
    assert order["status"] == "planned" and order["number"].startswith(
        f"MO-{order['planned_start'][:4]}-"
    )
    assert order["materials"] == [] and "release" in order["allowed_actions"]

    released = await order_action(client, admin, order, "release")
    assert released["status"] == "released" and released["bom_version"] == 1
    cot, dye = _mat(released, "COT-FAB"), _mat(released, "DYE-IND")
    assert (cot["gross_qty"], cot["reserved_qty"]) == ("900.0000", "400.0000")
    assert (dye["gross_qty"], dye["reserved_qty"]) == ("30.6000", "30.6000")
    b = await balance(client, admin, env["cot"]["id"], env["wh"]["id"])
    assert (b["on_hand"], b["reserved"], b["available"]) == ("400.0000", "400.0000", "0.0000")
    await _reconcile(admin.org_id)

    # Reserved stock can't be issued to anything else.
    res = await post_move(
        client, admin, "issue", env["cot"]["id"], env["wh"]["id"], "1", expect=409
    )
    assert res["detail"]["code"] == "INSUFFICIENT_STOCK"

    # A new BOM version doesn't change a released order.
    await make_bom(client, admin, env["shirt"]["id"], [(env["cot"]["id"], "10", "0")])
    req = ok(
        await client.get(
            f"{API}/production/orders/{order['id']}/requirements", headers=admin.headers
        )
    )
    assert req["bom_version"] == 1 and req["can_start_now"] is False
    line = next(ln for ln in req["lines"] if ln["item"]["sku"] == "COT-FAB")
    assert (
        line["still_needed"],
        line["reserved_qty"],
        line["free_stock"],
        line["shortfall_now"],
    ) == (
        "900.0000",
        "400.0000",
        "0.0000",
        "500.0000",
    )

    # Stock arrives; topping up the reservation covers the order.
    await stock_in(client, admin, env["cot"]["id"], env["wh"]["id"], "600")
    topped = await order_action(client, admin, released, "reserve")
    assert _mat(topped, "COT-FAB")["reserved_qty"] == "900.0000"
    req = ok(
        await client.get(
            f"{API}/production/orders/{order['id']}/requirements", headers=admin.headers
        )
    )
    assert req["can_start_now"] is True and req["fully_covered"] is True
    await _reconcile(admin.org_id)


async def test_backflush_output_until_complete(client: AsyncClient, admin) -> None:
    env = await _setup(client, admin)
    order = await make_order(
        client, admin, env["shirt"]["id"], env["line"]["id"], env["wh"]["id"], "60"
    )
    order = await order_action(client, admin, order, "release")

    posted = await order_action(client, admin, order, "output", expect=201, quantity="8")
    order = posted["order"]
    types = sorted(t["txn_type"] for t in posted["posting"]["transactions"])
    assert types == ["production_consumption", "production_consumption", "production_output"]
    assert order["status"] == "in_progress" and order["quantity_completed"] == "8.0000"
    cot = await balance(client, admin, env["cot"]["id"], env["wh"]["id"])
    assert (cot["on_hand"], cot["reserved"]) == ("880.0000", "780.0000")
    dye = await balance(client, admin, env["dye"]["id"], env["wh"]["id"])
    assert dye["on_hand"] == "45.9200"  # 50 − 8 × 0.51
    assert (await balance(client, admin, env["shirt"]["id"], env["wh"]["id"]))[
        "on_hand"
    ] == "8.0000"
    await _reconcile(admin.org_id)

    over = await order_action(client, admin, order, "output", expect=409, quantity="53")
    assert (
        over["detail"]["code"] == "OVER_PRODUCTION"
        and over["detail"]["params"]["remaining"] == "52.0000"
    )

    done = (await order_action(client, admin, order, "output", expect=201, quantity="52"))["order"]
    assert done["status"] == "completed" and done["quantity_completed"] == "60.0000"
    cot = await balance(client, admin, env["cot"]["id"], env["wh"]["id"])
    assert (cot["on_hand"], cot["reserved"]) == ("100.0000", "0.0000")
    dye = await balance(client, admin, env["dye"]["id"], env["wh"]["id"])
    assert (dye["on_hand"], dye["reserved"]) == ("19.4000", "0.0000")
    assert (await balance(client, admin, env["shirt"]["id"], env["wh"]["id"]))[
        "on_hand"
    ] == "60.0000"
    await _reconcile(admin.org_id)

    txns = ok(
        await client.get(
            f"{API}/inventory/transactions",
            headers=admin.headers,
            params={"reference_type": "production_order", "reference_id": order["id"]},
        )
    )
    assert txns["total"] == 6
    reversal = await client.post(
        f"{API}/inventory/transactions/{txns['items'][0]['id']}/reverse", headers=admin.headers
    )
    assert reversal.json()["detail"]["code"] == "NOT_REVERSIBLE"


async def test_output_posting_is_idempotent(client: AsyncClient, admin) -> None:
    env = await _setup(client, admin)
    order = await make_order(
        client, admin, env["shirt"]["id"], env["line"]["id"], env["wh"]["id"], "10"
    )
    order = await order_action(client, admin, order, "release")
    headers = {**admin.headers, "Idempotency-Key": "mo-output-0001"}
    url = f"{API}/production/orders/{order['id']}/output"
    first = await client.post(url, headers=headers, json={"quantity": "3"})
    second = await client.post(url, headers=headers, json={"quantity": "3"})
    assert first.status_code == second.status_code == 201
    assert second.headers.get("idempotent-replayed") == "true"
    assert (await balance(client, admin, env["shirt"]["id"], env["wh"]["id"]))[
        "on_hand"
    ] == "3.0000"
    missing = await client.post(url, headers=admin.headers, json={"quantity": "1"})
    assert missing.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


async def test_complete_early_and_cancel_release_reservations(client: AsyncClient, admin) -> None:
    env = await _setup(client, admin)
    args = (env["shirt"]["id"], env["line"]["id"], env["wh"]["id"])
    a = await order_action(client, admin, await make_order(client, admin, *args, "10"), "release")
    a = (await order_action(client, admin, a, "output", expect=201, quantity="4"))["order"]
    a = await order_action(client, admin, a, "complete", comment="Loom breakdown; short closed")
    assert a["status"] == "completed" and a["quantity_completed"] == "4.0000"
    assert all(m["reserved_qty"] == "0.0000" for m in a["materials"])

    b = await order_action(client, admin, await make_order(client, admin, *args, "20"), "release")
    assert _mat(b, "COT-FAB")["reserved_qty"] == "300.0000"
    b = await order_action(client, admin, b, "cancel", comment="Customer cancelled")
    assert b["status"] == "cancelled" and b["cancel_reason"] == "Customer cancelled"
    cot = await balance(client, admin, env["cot"]["id"], env["wh"]["id"])
    assert cot["reserved"] == "0.0000"
    again = await order_action(client, admin, b, "cancel", expect=409)
    assert again["detail"]["code"] == "INVALID_TRANSITION"

    c = await order_action(client, admin, await make_order(client, admin, *args, "5"), "release")
    c = await order_action(client, admin, c, "start")
    assert c["status"] == "in_progress"
    no_cancel = await order_action(client, admin, c, "cancel", expect=409)
    assert no_cancel["detail"]["code"] == "INVALID_TRANSITION"
    await _reconcile(admin.org_id)


async def test_manual_production_postings_through_the_ledger(client: AsyncClient, admin) -> None:
    env = await _setup(client, admin)
    order = await make_order(
        client, admin, env["shirt"]["id"], env["line"]["id"], env["wh"]["id"], "20"
    )
    order = await order_action(client, admin, order, "release")
    pm = await create_user(client, admin, "production_manager")
    ref = {"type": "production_order", "id": order["id"]}

    await post_move(
        client, pm, "production_consumption", env["cot"]["id"], env["wh"]["id"], "60", reference=ref
    )
    cot = await balance(client, admin, env["cot"]["id"], env["wh"]["id"])
    assert (cot["on_hand"], cot["reserved"]) == ("940.0000", "240.0000")  # 300 reserved − 60

    consumed = ok(
        await client.post(
            f"{API}/production/orders/{order['id']}/consume",
            headers={**pm.headers, **key()},
            json={"lines": [{"item_id": env["cot"]["id"], "quantity": "250"}]},
        ),
        201,
    )
    mat = _mat(consumed["order"], "COT-FAB")
    assert (mat["issued_qty"], mat["reserved_qty"]) == ("310.0000", "0.0000")
    cot = await balance(client, admin, env["cot"]["id"], env["wh"]["id"])
    assert (cot["on_hand"], cot["reserved"]) == ("690.0000", "0.0000")  # 10 beyond reservation

    await post_move(
        client, pm, "production_output", env["shirt"]["id"], env["wh"]["id"], "4", reference=ref
    )
    shown = ok(await client.get(f"{API}/production/orders/{order['id']}", headers=pm.headers))
    assert shown["quantity_completed"] == "4.0000" and shown["status"] == "in_progress"
    assert _mat(shown, "DYE-IND")["issued_qty"] == "0.0000"  # no backflush via the ledger

    button = await make_item(client, admin, sku="BTN")
    await stock_in(client, admin, button["id"], env["wh"]["id"], "10")
    not_in_bom = await post_move(
        client,
        pm,
        "production_consumption",
        button["id"],
        env["wh"]["id"],
        "1",
        expect=409,
        reference=ref,
    )
    assert not_in_bom["detail"]["code"] == "NOT_IN_BOM"
    other = await make_warehouse(client, admin, "OTHER")
    await stock_in(client, admin, env["cot"]["id"], other["id"], "10")
    wrong_wh = await post_move(
        client,
        pm,
        "production_consumption",
        env["cot"]["id"],
        other["id"],
        "1",
        expect=409,
        reference=ref,
    )
    assert wrong_wh["detail"]["code"] == "WRONG_WAREHOUSE"
    wrong_item = await post_move(
        client,
        pm,
        "production_output",
        env["cot"]["id"],
        env["wh"]["id"],
        "1",
        expect=409,
        reference=ref,
    )
    assert wrong_item["detail"]["code"] == "WRONG_ITEM"
    # Production managers post production movements only.
    await post_move(client, pm, "issue", env["cot"]["id"], env["wh"]["id"], "1", expect=403)
    await _reconcile(admin.org_id)


async def test_order_rules_and_permissions(client: AsyncClient, admin) -> None:
    env = await _setup(client, admin)
    line, wh = env["line"]["id"], env["wh"]["id"]
    raw = await make_order(client, admin, env["cot"]["id"], line, wh, expect=400)
    assert raw["detail"]["code"] == "NOT_PRODUCIBLE"
    await make_order(
        client,
        admin,
        env["shirt"]["id"],
        line,
        wh,
        start=days_ahead(17),
        end=days_ahead(13),
        expect=400,
    )

    trouser = await make_item(client, admin, sku="TROUSER", item_type="finished_good", uom="pcs")
    no_bom = await make_order(client, admin, trouser["id"], line, wh, as_draft=True)
    assert no_bom["status"] == "draft" and no_bom["allowed_actions"][:2] == ["plan", "release"]
    planned = await order_action(client, admin, no_bom, "plan")
    assert planned["status"] == "planned"
    stale = await order_action(client, admin, no_bom, "release", expect=409)
    assert stale["detail"]["code"] == "VERSION_CONFLICT"
    missing = await order_action(client, admin, planned, "release", expect=409)
    assert missing["detail"]["code"] == "NO_ACTIVE_BOM"

    order = await make_order(client, admin, env["shirt"]["id"], line, wh, "10")
    released = await order_action(client, admin, order, "release")
    blocked = await client.patch(
        f"{API}/production/orders/{order['id']}",
        headers=admin.headers,
        json={"version": released["version"], "quantity": "12"},
    )
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "ORDER_RELEASED"
    moved = ok(
        await client.patch(
            f"{API}/production/orders/{order['id']}",
            headers=admin.headers,
            json={"version": released["version"], "planned_end": days_ahead(20), "priority": 1},
        )
    )
    assert moved["planned_end"] == days_ahead(20) and moved["priority"] == 1

    inv = await create_user(client, admin, "inventory_manager")
    assert (
        await client.post(
            f"{API}/production/orders",
            headers=inv.headers,
            json={
                "item_id": env["shirt"]["id"],
                "line_id": line,
                "warehouse_id": wh,
                "quantity": "1",
                "planned_start": days_ahead(13),
                "planned_end": days_ahead(13),
            },
        )
    ).status_code == 403
    listed = ok(await client.get(f"{API}/production/orders", headers=inv.headers))
    assert listed["total"] == 2
    assert all("release" not in o["allowed_actions"] for o in listed["items"])
    only_released = ok(
        await client.get(
            f"{API}/production/orders", headers=inv.headers, params={"status": "released"}
        )
    )
    assert [o["number"] for o in only_released["items"]] == [order["number"]]


async def test_production_is_tenant_scoped(client: AsyncClient, admin, other_admin) -> None:
    env = await _setup(client, admin)
    order = await make_order(client, admin, env["shirt"]["id"], env["line"]["id"], env["wh"]["id"])
    for url in (
        f"{API}/production/orders/{order['id']}",
        f"{API}/production/orders/{order['id']}/requirements",
        f"{API}/production/boms/{env['bom']['id']}",
    ):
        assert (await client.get(url, headers=other_admin.headers)).status_code == 404
    res = await order_action(client, other_admin, order, "release", expect=404)
    assert res["detail"]["code"] == "NOT_FOUND"
    # Their line/warehouse ids are unknown to us, too.
    await make_order(
        client, other_admin, env["shirt"]["id"], env["line"]["id"], env["wh"]["id"], expect=404
    )
    assert (
        ok(await client.get(f"{API}/production/orders", headers=other_admin.headers))["total"] == 0
    )


async def test_production_order_exhaustive_transition_matrix(client: AsyncClient, admin) -> None:
    """PROD-03: every allowed production order transition succeeds and every other
    gets 409 INVALID_TRANSITION."""
    env = await _setup(client, admin)
    shirt_id = env["shirt"]["id"]
    line_id = env["line"]["id"]
    wh_id = env["wh"]["id"]

    statuses = ["draft", "planned", "released", "in_progress", "completed", "cancelled"]

    allowed_by_status = {
        "draft": {"plan", "release", "cancel"},
        "planned": {"release", "cancel"},
        "released": {"start", "complete", "cancel"},
        "in_progress": {"complete"},
        "completed": set(),
        "cancelled": set(),
    }

    all_actions = ["plan", "release", "start", "complete", "cancel"]

    async def make_target_order(target_status: str) -> dict[str, Any]:
        order = await make_order(client, admin, shirt_id, line_id, wh_id, "10", as_draft=True)
        if target_status == "draft":
            return order
        if target_status == "cancelled":
            return await order_action(client, admin, order, "cancel", comment="cancelled draft")
        if target_status == "planned":
            return await order_action(client, admin, order, "plan")
        order = await order_action(client, admin, order, "release")
        if target_status == "released":
            return order
        order = await order_action(client, admin, order, "start")
        if target_status == "in_progress":
            return order
        if target_status == "completed":
            return await order_action(client, admin, order, "complete", comment="finished")
        raise ValueError(f"Unknown status: {target_status}")

    for st in statuses:
        sample_order = await make_target_order(st)
        allowed = allowed_by_status[st]
        for action in all_actions:
            if action in allowed:
                fresh_order = await make_target_order(st)
                res = await order_action(
                    client,
                    admin,
                    fresh_order,
                    action,
                    expect=200,
                    **({"comment": "action comment"} if action in ("cancel", "complete") else {}),
                )
                assert res["id"] == fresh_order["id"]
            else:
                err = await order_action(
                    client,
                    admin,
                    sample_order,
                    action,
                    expect=409,
                    **({"comment": "action comment"} if action in ("cancel", "complete") else {}),
                )
                assert err["detail"]["code"] == "INVALID_TRANSITION", (
                    f"Expected INVALID_TRANSITION for {action} on {st}, got {err}"
                )
