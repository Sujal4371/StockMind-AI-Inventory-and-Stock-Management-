"""Synthetic demo dataset (DATA-01), and checks that rely on it: dashboard KPIs against SQL
(INV-10) and supplier reliability against an independent calculation (PROC-08)."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient

from app.database import SessionLocal, set_tenant
from app.procurement.suppliers import performance
from app.seed.textile_demo import generate
from tests.conftest import PASSWORD, login, owner_conn

END = date(2026, 9, 30)  # fixed, so the dataset (and its hash) doesn't depend on the day
DATA_SOURCE_TABLES = (
    "items", "warehouses", "suppliers", "production_lines", "boms", "production_orders",
    "purchase_orders", "goods_receipts", "quotations", "stock_transactions",
)  # fmt: skip


async def test_same_seed_gives_the_same_data() -> None:
    a = await generate(
        seed=7, weeks=8, end_date=END, email_domain="a.example.com", password=PASSWORD
    )
    b = await generate(
        seed=7, weeks=8, end_date=END, email_domain="b.example.com", password=PASSWORD
    )
    c = await generate(
        seed=8, weeks=8, end_date=END, email_domain="c.example.com", password=PASSWORD
    )
    assert a.org_id != b.org_id
    assert a.fingerprint == b.fingerprint and a.counts == b.counts
    assert c.fingerprint != a.fingerprint
    assert a.counts["stock_transactions"] > 500 and a.counts["purchase_orders"] > 10
    with pytest.raises(ValueError, match="already exists"):
        await generate(
            seed=7, weeks=8, end_date=END, email_domain="a.example.com", password=PASSWORD
        )
    with pytest.raises(ValueError):
        await generate(weeks=2, password=PASSWORD)


async def test_history_is_dated_when_it_happened_not_when_the_seed_ran() -> None:
    result = await generate(
        seed=7, weeks=8, end_date=END, email_domain="d.example.com", password=PASSWORD
    )
    org = str(result.org_id)
    tz = ZoneInfo("Asia/Kolkata")
    first = datetime.combine(result.start_date, datetime.min.time(), tz)
    last = datetime.combine(END + timedelta(days=1), datetime.min.time(), tz)
    stamps = {
        "items": "created_at", "suppliers": "created_at", "boms": "created_at",
        "supplier_price_history": "created_at", "purchase_orders": "created_at",
        "po_status_history": "created_at", "goods_receipts": "created_at",
        "production_orders": "created_at", "quotations": "created_at",
        "stock_transactions": "posted_at",
    }  # fmt: skip
    for table, column in stamps.items():
        lo, hi = _sql(org, f"SELECT min({column}), max({column}) FROM {table}")[0]  # noqa: S608
        assert first <= lo and hi < last, (table, lo, hi)
    # The audit trail follows the same clock; only the record of the generation itself is real.
    audit = "SELECT min(created_at), max(created_at) FROM audit_logs WHERE action <> 'demo.seed'"
    (lo, hi), (seeded,) = (
        _sql(org, audit)[0],
        _sql(org, "SELECT created_at FROM audit_logs WHERE action = 'demo.seed'")[0],
    )
    assert first <= lo and hi < last and seeded > last


def _sql(org_id: str, query: str, *params: object) -> list[tuple]:
    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (org_id,))
        return conn.execute(query, params).fetchall()


@pytest.mark.slow
async def test_full_demo_dataset(client: AsyncClient) -> None:
    result = await generate(seed=42, end_date=END, password=PASSWORD)
    org = str(result.org_id)
    counts = result.counts
    assert result.weeks == 156 and result.start_date == date(2023, 10, 2)

    # Size (Phase 1 §12, Phase 3 row): ~60 items, 6 suppliers, 3 lines, 2 warehouses, ~400 POs
    assert 55 <= counts["items"] <= 65
    assert (counts["suppliers"], counts["production_lines"], counts["warehouses"]) == (6, 3, 2)
    assert 320 <= counts["purchase_orders"] <= 480, counts["purchase_orders"]
    assert counts["production_orders"] > 500 and counts["stock_transactions"] > 10_000

    # Labelled synthetic, in a demo organisation.
    assert _sql(org, "SELECT is_demo FROM organizations WHERE id = %s", org) == [(True,)]
    for table in DATA_SOURCE_TABLES:
        assert _sql(org, f"SELECT count(*) FROM {table} WHERE data_source <> 'synthetic'") == [
            (0,)
        ], table

    # Enough history: ≥ 104 weeks of sales per finished good; ≥ 20 deliveries per supplier.
    weeks = _sql(
        org,
        "SELECT i.sku, count(DISTINCT date_trunc('week', t.occurred_at)) FROM stock_transactions t "
        "JOIN items i ON i.id = t.item_id WHERE t.reference_type = 'sales' GROUP BY i.sku",
    )
    assert len(weeks) == 14 and min(n for _, n in weeks) >= 104
    deliveries = dict(
        _sql(
            org,
            "SELECT s.code, count(*) FROM supplier_deliveries d JOIN suppliers s "
            "ON s.id = d.supplier_id WHERE d.first_receipt_date IS NOT NULL GROUP BY s.code",
        )
    )
    assert len(deliveries) == 6 and min(deliveries.values()) >= 20, deliveries

    # Ledger invariants: balances equal the sum of movements; nothing ever went negative;
    # reservations equal what open production orders hold.
    assert (
        _sql(
            org,
            "SELECT b.item_id FROM inventory_balances b LEFT JOIN (SELECT item_id, warehouse_id, "
            "sum(direction * quantity) q FROM stock_transactions GROUP BY 1, 2) t "
            "USING (item_id, warehouse_id) WHERE b.on_hand <> coalesce(t.q, 0)",
        )
        == []
    )
    assert _sql(org, "SELECT count(*) FROM stock_transactions WHERE balance_after < 0") == [(0,)]
    assert (
        _sql(
            org,
            "SELECT b.item_id FROM inventory_balances b LEFT JOIN ("
            "SELECT m.item_id, m.warehouse_id, "
            "sum(m.reserved_qty) r FROM production_order_materials m GROUP BY 1, 2) m "
            "USING (item_id, warehouse_id) WHERE b.reserved <> coalesce(m.r, 0)",
        )
        == []
    )
    # Receipts: accepted never exceeds ordered; GRN lines add up to the PO lines.
    assert (
        _sql(
            org,
            "SELECT l.id FROM purchase_order_lines l LEFT JOIN ("
            "SELECT po_line_id, sum(qty_accepted) a, "
            "sum(qty_rejected) r FROM goods_receipt_lines GROUP BY 1) g ON g.po_line_id = l.id "
            "WHERE l.qty_accepted > l.qty_ordered OR l.qty_accepted <> coalesce(g.a, 0) "
            "OR l.qty_rejected <> coalesce(g.r, 0)",
        )
        == []
    )
    # Approval rules held for every generated PO.
    users = dict(_sql(org, "SELECT email, id FROM users WHERE org_id = %s", org))
    owner, head = (
        users["owner@stockmind-demo.example.com"],
        users["purchase.head@stockmind-demo.example.com"],
    )
    approvals = _sql(
        org,
        "SELECT total_amount, approved_by, created_by FROM purchase_orders "
        "WHERE approved_by IS NOT NULL",
    )
    assert approvals and all(by != created for _, by, created in approvals)
    assert all(by == owner for total, by, _ in approvals if total > Decimal("500000"))
    assert {by for total, by, _ in approvals if total <= Decimal("500000")} == {head}
    statuses = dict(_sql(org, "SELECT status, count(*) FROM purchase_orders GROUP BY 1"))
    assert {"draft", "pending_approval", "approved", "received", "cancelled"} <= set(statuses)

    # PROC-08 on seed data: the API's figures equal an independent calculation.
    rows = _sql(
        org,
        "SELECT supplier_id, lateness_days FROM supplier_deliveries WHERE first_receipt_date >= %s",
        datetime.now(ZoneInfo("Asia/Kolkata")).date() - timedelta(days=730),
    )
    by_supplier: dict[str, list[int]] = defaultdict(list)
    for supplier_id, lateness in rows:
        by_supplier[str(supplier_id)].append(lateness)
    async with SessionLocal() as db:
        await set_tenant(db, result.org_id)
        for supplier_id, values in by_supplier.items():
            perf = await performance(db, result.org_id, supplier_id)  # type: ignore[arg-type]
            late = [max(0, v) for v in values]
            assert perf.deliveries == len(values)
            expected_on_time = Decimal(sum(1 for v in values if v <= 0)) / len(values)
            assert perf.on_time_rate == expected_on_time.quantize(Decimal("0.0001"))
            assert perf.median_lateness_days == Decimal(str(statistics.median(late))).quantize(
                Decimal("0.0001")
            )
            p90 = statistics.quantiles(late, n=10, method="inclusive")[8]
            assert perf.p90_lateness_days == Decimal(str(p90)).quantize(Decimal("0.0001"))

    # INV-10 on seed data: dashboard KPIs equal direct SQL.
    session = await login(client, result.admin_email)
    dash = (await client.get("/api/v1/inventory/dashboard", headers=session.headers)).json()
    (value,) = _sql(
        org,
        "SELECT coalesce(sum(b.on_hand * i.standard_cost), 0)::numeric(18,2) "
        "FROM inventory_balances b "
        "JOIN items i ON i.id = b.item_id WHERE i.is_active",
    )[0]
    assert dash["stock_value"] == f"{value:.2f}"
    assert dash["sku_count"] == counts["items"]
    status_counts = dict(
        _sql(
            org,
            """
            SELECT status, count(*) FROM (
              SELECT CASE
                WHEN b.on_hand <= 0 AND b.reserved <= 0 AND p.item_id IS NULL THEN 'EMPTY'
                WHEN b.on_hand - b.reserved <= 0 THEN 'OUT'
                WHEN p.safety_stock > 0 AND b.on_hand < p.safety_stock THEN 'BELOW_SAFETY'
                WHEN p.reorder_level > 0 AND b.on_hand - b.reserved <= p.reorder_level THEN 'LOW'
                ELSE 'OK' END AS status
              FROM inventory_balances b JOIN items i ON i.id = b.item_id AND i.is_active
              LEFT JOIN stock_policies p
                ON p.item_id = b.item_id AND p.warehouse_id = b.warehouse_id
            ) s GROUP BY status
            """,
        )
    )
    assert dash["out_of_stock_count"] == status_counts.get("OUT", 0)
    assert dash["below_safety_count"] == status_counts.get("BELOW_SAFETY", 0)
    assert dash["low_stock_count"] == status_counts.get("LOW", 0)
