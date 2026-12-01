"""Structural guards that keep holding as modules are added: every API route needs a signed-in
user and a reviewed permission (enforced for every role), and every tenant table is protected
by forced row-level security."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from app.core.permissions import Permission, permissions_for
from app.main import app
from tests.conftest import Session, create_user, owner_conn

# Routes a signed-out visitor may call.
PUBLIC = {
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/password-reset/request"),
    ("POST", "/api/v1/auth/password-reset/confirm"),
}
# Tables with an org_id that RLS deliberately doesn't cover: the tenant registry itself,
# and authentication tables read before a tenant is known (login looks users up by email).
RLS_EXEMPT = {"organizations", "users", "refresh_tokens", "password_reset_tokens", "jobs"}


def _routes() -> list[tuple[str, str]]:
    spec = app.openapi()
    return sorted(
        (method.upper(), path)
        for path, ops in spec["paths"].items()
        for method in ops
        if path.startswith("/api/v1/")
    )


def test_route_inventory_is_complete() -> None:
    routes = _routes()
    assert len(routes) > 100  # Phase 2 + 3 surface; a sudden drop means routers went missing
    assert PUBLIC <= set(routes)  # the public list names real routes


@pytest.mark.parametrize(("method", "path"), [r for r in _routes() if r not in PUBLIC])
async def test_every_route_requires_authentication(
    client: AsyncClient, method: str, path: str
) -> None:
    url = path
    while "{" in url:
        start, end = url.index("{"), url.index("}")
        url = url[:start] + str(uuid.uuid4()) + url[end + 1 :]
    res = await client.request(method, url, json={} if method in ("POST", "PUT", "PATCH") else None)
    assert res.status_code == 401, (method, path, res.status_code, res.text)
    assert res.json()["detail"]["code"] == "NOT_AUTHENTICATED"


def test_every_tenant_table_has_forced_row_level_security() -> None:
    with owner_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid)
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
            JOIN information_schema.columns col
              ON col.table_schema = 'public' AND col.table_name = c.relname
             AND col.column_name = 'org_id'
            WHERE c.relkind = 'r'
            ORDER BY c.relname
            """
        ).fetchall()
    tenant_tables = {name: (rls, force, policy) for name, rls, force, policy in rows}
    assert len(tenant_tables) > 30
    unprotected = {
        name
        for name, (rls, force, policy) in tenant_tables.items()
        if name not in RLS_EXEMPT and name != "uoms" and not (rls and force and policy)
    }
    assert unprotected == set()
    # Global units are shared read-only rows: RLS is on (not forced, so migrations can seed them).
    assert tenant_tables["uoms"][0] and tenant_tables["uoms"][2]


# ── SEC-03: the permission each route needs, for every role ─────────────────────────────────

# Reviewed against Phase 1 §2.3. A new route must be added here, so its permission is a
# deliberate choice. Paths are relative to /api/v1.
EXPECTED_PERMISSION: dict[tuple[str, str], str] = {
    # Platform (Phase 2)
    ("GET", "/audit-logs"): "audit.read",
    ("PATCH", "/settings"): "org.settings.manage",
    ("GET", "/users"): "users.manage",
    ("POST", "/users"): "users.manage",
    ("GET", "/users/{user_id}"): "users.manage",
    ("PATCH", "/users/{user_id}"): "users.manage",
    ("POST", "/users/{user_id}/deactivate"): "users.manage",
    ("POST", "/users/{user_id}/reactivate"): "users.manage",
    # Items, units, warehouses
    ("GET", "/items"): "items.read",
    ("POST", "/items"): "items.write",
    ("GET", "/items/export.csv"): "items.read",
    ("POST", "/items/import"): "items.write",
    ("GET", "/items/{item_id}"): "items.read",
    ("PATCH", "/items/{item_id}"): "items.write",
    ("GET", "/items/{item_id}/uom-conversions"): "items.read",
    ("PUT", "/items/{item_id}/uom-conversions"): "items.write",
    ("DELETE", "/items/{item_id}/uom-conversions/{uom_id}"): "items.write",
    ("GET", "/items/{item_id}/price-history"): "suppliers.read",
    ("GET", "/items/{item_id}/supplier-offers"): "suppliers.read",
    ("GET", "/categories"): "items.read",
    ("POST", "/categories"): "items.write",
    ("GET", "/uoms"): "items.read",
    ("POST", "/uoms"): "items.write",
    ("GET", "/warehouses"): "items.read",
    ("POST", "/warehouses"): "warehouses.write",
    ("GET", "/warehouses/{warehouse_id}"): "items.read",
    ("PATCH", "/warehouses/{warehouse_id}"): "warehouses.write",
    # Stock
    ("GET", "/inventory/balances"): "stock.read",
    ("GET", "/inventory/balances/export.csv"): "stock.read",
    ("GET", "/inventory/dashboard"): "stock.read",
    ("GET", "/inventory/policies"): "stock.read",
    ("PUT", "/inventory/policies"): "items.write",
    ("GET", "/inventory/transactions"): "stock.read",
    ("GET", "/inventory/transactions/export.csv"): "stock.read",
    ("GET", "/inventory/transactions/{txn_id}"): "stock.read",
    ("POST", "/inventory/transactions/{txn_id}/reverse"): "stock.adjust",
    # Alerts: anyone who can see stock can acknowledge or resolve; every action is audited.
    ("GET", "/alerts"): "stock.read",
    ("POST", "/alerts/{alert_id}/acknowledge"): "stock.read",
    ("POST", "/alerts/{alert_id}/resolve"): "stock.read",
    # Suppliers and quotations
    ("GET", "/suppliers"): "suppliers.read",
    ("POST", "/suppliers"): "suppliers.write",
    ("GET", "/suppliers/{supplier_id}"): "suppliers.read",
    ("PATCH", "/suppliers/{supplier_id}"): "suppliers.write",
    ("GET", "/suppliers/{supplier_id}/items"): "suppliers.read",
    ("PUT", "/suppliers/{supplier_id}/items/{item_id}"): "suppliers.write",
    ("DELETE", "/suppliers/{supplier_id}/items/{item_id}"): "suppliers.write",
    ("GET", "/suppliers/{supplier_id}/performance"): "suppliers.read",
    ("GET", "/procurement/quotations"): "suppliers.read",
    ("POST", "/procurement/quotations"): "quotations.write",
    ("GET", "/procurement/quotations/compare"): "suppliers.read",
    ("GET", "/procurement/quotations/{quotation_id}"): "suppliers.read",
    ("PATCH", "/procurement/quotations/{quotation_id}"): "quotations.write",
    ("POST", "/procurement/quotations/{quotation_id}/accept"): "quotations.write",
    ("POST", "/procurement/quotations/{quotation_id}/reject"): "quotations.write",
    # Requisitions (cancel: readers pass; the handler then allows only the requester)
    ("GET", "/procurement/requisitions"): "po.read",
    ("POST", "/procurement/requisitions"): "requisition.create",
    ("GET", "/procurement/requisitions/{requisition_id}"): "po.read",
    ("PATCH", "/procurement/requisitions/{requisition_id}"): "requisition.create",
    ("POST", "/procurement/requisitions/{requisition_id}/submit"): "requisition.create",
    ("POST", "/procurement/requisitions/{requisition_id}/approve"): "requisition.approve",
    ("POST", "/procurement/requisitions/{requisition_id}/reject"): "requisition.approve",
    ("POST", "/procurement/requisitions/{requisition_id}/cancel"): "po.read",
    ("POST", "/procurement/requisitions/{requisition_id}/convert"): "po.create",
    # Purchase orders and receipts
    ("GET", "/procurement/purchase-orders"): "po.read",
    ("POST", "/procurement/purchase-orders"): "po.create",
    ("GET", "/procurement/purchase-orders/{po_id}"): "po.read",
    ("PATCH", "/procurement/purchase-orders/{po_id}"): "po.create",
    ("GET", "/procurement/purchase-orders/{po_id}/history"): "po.read",
    ("POST", "/procurement/purchase-orders/{po_id}/submit"): "po.submit",
    ("POST", "/procurement/purchase-orders/{po_id}/approve"): "po.approve",
    ("POST", "/procurement/purchase-orders/{po_id}/reject"): "po.approve",
    ("POST", "/procurement/purchase-orders/{po_id}/mark-ordered"): "po.order",
    ("PATCH", "/procurement/purchase-orders/{po_id}/lines/{line_id}/expected-date"): "po.order",
    ("POST", "/procurement/purchase-orders/{po_id}/cancel"): "po.cancel",
    ("POST", "/procurement/purchase-orders/{po_id}/close-short"): "po.cancel",
    ("POST", "/procurement/purchase-orders/{po_id}/receipts"): "grn.post",
    ("GET", "/procurement/receipts"): "po.read",
    ("GET", "/procurement/receipts/{grn_id}"): "po.read",
    # Production
    ("GET", "/production/boms"): "production.read",
    ("POST", "/production/boms"): "production.write",
    ("GET", "/production/boms/{bom_id}"): "production.read",
    ("POST", "/production/boms/{bom_id}/activate"): "production.write",
    ("GET", "/production/lines"): "production.read",
    ("POST", "/production/lines"): "production.write",
    ("PATCH", "/production/lines/{line_id}"): "production.write",
    ("GET", "/production/holidays"): "production.read",
    ("POST", "/production/holidays"): "production.write",
    ("DELETE", "/production/holidays/{holiday_id}"): "production.write",
    ("GET", "/production/orders"): "production.read",
    ("POST", "/production/orders"): "production.write",
    ("GET", "/production/orders/{order_id}"): "production.read",
    ("PATCH", "/production/orders/{order_id}"): "production.write",
    ("GET", "/production/orders/{order_id}/requirements"): "production.read",
    **{
        ("POST", f"/production/orders/{{order_id}}/{action}"): "production.write"
        for action in ("plan", "release", "reserve", "start", "complete", "cancel")
    },
    # Forecasting (Phase 4)
    ("GET", "/forecasts/history"): "forecast.read",
    ("POST", "/forecasts/rebuild-history"): "forecast.train",
    ("POST", "/forecasts/runs"): "forecast.train",
    ("GET", "/forecasts/runs"): "forecast.read",
    ("GET", "/forecasts/runs/{run_id}"): "forecast.read",
    ("GET", "/forecasts/items/{item_id}"): "forecast.read",
    ("POST", "/forecasts/items/{item_id}/activate"): "forecast.train",
    # Digital Twin (Phase 5)
    ("POST", "/simulations/snapshots"): "sim.run",
    ("GET", "/simulations/snapshots"): "sim.read",
    ("GET", "/simulations/snapshots/{snapshot_id}"): "sim.read",
    ("GET", "/simulations/scenarios"): "sim.read",
    ("POST", "/simulations/scenarios"): "sim.save",
    ("POST", "/simulations/run"): "sim.run",
    ("GET", "/simulations/runs"): "sim.read",
    ("GET", "/simulations/{run_id}/daily"): "sim.read",
    ("POST", "/simulations/{run_id}/mitigations/{mitigation_id}/apply"): "sim.run",
    ("GET", "/simulations/{run_id}"): "sim.read",
}
# Any signed-in user (each handler scopes the data to the caller or their organisation).
ANY_SIGNED_IN = {
    ("GET", "/auth/me"),
    ("GET", "/settings"),
    ("GET", "/jobs/{job_id}"),
    ("GET", "/users/directory"),  # names and roles only
}
# The permission depends on the body (movement type), so the handler checks it.
# Covered by test_movement_permissions_by_role and test_production_postings_need_permission.
CHECKED_IN_HANDLER = {
    ("POST", "/inventory/transactions"),
    ("POST", "/production/orders/{order_id}/consume"),
    ("POST", "/production/orders/{order_id}/output"),
}
ROLES = (
    "admin",
    "inventory_manager",
    "procurement_manager",
    "production_manager",
    "business_owner",
)


def _rel(path: str) -> str:
    return path.removeprefix("/api/v1")


def _fill(path: str) -> str:
    while "{" in path:
        start, end = path.index("{"), path.index("}")
        path = path[:start] + str(uuid.uuid4()) + path[end + 1 :]
    return path


def test_every_route_has_a_reviewed_permission() -> None:
    routes = {(m, _rel(p)) for m, p in _routes()}
    public = {(m, _rel(p)) for m, p in PUBLIC}
    listed = set(EXPECTED_PERMISSION) | ANY_SIGNED_IN | CHECKED_IN_HANDLER | public
    assert routes - listed == set(), "add the new routes to EXPECTED_PERMISSION"
    assert listed - routes == set(), "remove routes that no longer exist"
    assert set(EXPECTED_PERMISSION.values()) <= {p.value for p in Permission}


async def test_each_role_gets_exactly_the_routes_its_permissions_allow(
    client: AsyncClient, admin: Session
) -> None:
    users = {"admin": admin}
    for role in ROLES[1:]:
        users[role] = await create_user(client, admin, role)
    wrong = []
    for (method, path), needed in sorted(
        {**EXPECTED_PERMISSION, **dict.fromkeys(ANY_SIGNED_IN, None)}.items()
    ):
        for role, user in users.items():
            res = await client.request(
                method,
                f"/api/v1{_fill(path)}",
                headers={**user.headers, "Idempotency-Key": uuid.uuid4().hex},
                json={} if method in ("POST", "PUT", "PATCH") else None,
            )
            denied = res.status_code == 403
            body = res.json() if denied else {}
            should_deny = needed is not None and needed not in permissions_for(role)
            if denied != should_deny or (
                denied
                and (
                    body["detail"]["code"] != "INSUFFICIENT_PERMISSIONS"
                    or body["detail"]["params"]["required"] != [needed]
                )
            ):
                wrong.append((method, path, role, res.status_code, needed))
    assert wrong == []


async def test_production_postings_need_permission(client: AsyncClient, admin: Session) -> None:
    """consume/output accept stock.post or stock.post.production (checked in the handler)."""
    for role in ROLES:
        user = admin if role == "admin" else await create_user(client, admin, role)
        allowed = permissions_for(role) & {Permission.STOCK_POST, Permission.STOCK_POST_PRODUCTION}
        order = f"/api/v1/production/orders/{uuid.uuid4()}"
        for action, body in (
            ("output", {"quantity": "1"}),
            ("consume", {"lines": [{"item_id": str(uuid.uuid4()), "quantity": "1"}]}),
        ):
            res = await client.post(
                f"{order}/{action}",
                headers={**user.headers, "Idempotency-Key": uuid.uuid4().hex},
                json=body,
            )
            assert res.status_code == (404 if allowed else 403), (role, action, res.text)
