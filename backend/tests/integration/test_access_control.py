"""SEC-02 tenant isolation (API + RLS) and SEC-03 permission enforcement."""

from __future__ import annotations

import psycopg
import pytest
from httpx import AsyncClient

from app.core.permissions import ROLE_PERMISSIONS, UserRole
from tests.conftest import APP_ROLE, APP_ROLE_PASSWORD, OWNER_BASE, TEST_DB, create_user

API = "/api/v1"
ROLES = [r.value for r in UserRole if r != UserRole.ADMIN]


# ── SEC-03: permissions ───────────────────────────────────────────────────────


@pytest.mark.parametrize("role", ROLES)
async def test_role_permissions_on_phase2_endpoints(client: AsyncClient, admin, role: str) -> None:
    member = await create_user(client, admin, role)
    perms = {p.value for p in ROLE_PERMISSIONS[UserRole(role)]}

    me = (await client.get(f"{API}/auth/me", headers=member.headers)).json()
    assert set(me["permissions"]) == perms

    expectations = [
        ("GET", f"{API}/users", None, "users.manage"),
        (
            "POST",
            f"{API}/users",
            {
                "email": f"x-{role}@example.com",
                "full_name": "X Y",
                "role": "admin",
                "password": "Loom-Shuttle-42!",
            },
            "users.manage",
        ),
        ("GET", f"{API}/audit-logs", None, "audit.read"),
        ("PATCH", f"{API}/settings", {"version": 1, "firm_fence_days": 10}, "org.settings.manage"),
    ]
    for method, url, body, needed in expectations:
        res = await client.request(method, url, headers=member.headers, json=body)
        if needed in perms:
            assert res.status_code < 400, (role, url, res.text)
        else:
            assert res.status_code == 403, (role, url, res.text)
            detail = res.json()["detail"]
            assert detail["code"] == "INSUFFICIENT_PERMISSIONS"
            assert detail["params"]["required"] == [needed]

    assert (await client.get(f"{API}/settings", headers=member.headers)).status_code == 200


# ── SEC-02: tenant isolation through the API ─────────────────────────────────


async def test_other_tenants_resources_are_404(client: AsyncClient, admin, other_admin) -> None:
    victim = (
        await client.post(
            f"{API}/users",
            headers=admin.headers,
            json={
                "email": "victim@example.com",
                "full_name": "Victim",
                "role": "inventory_manager",
                "password": "Loom-Shuttle-42!",
            },
        )
    ).json()

    for method, url, body in [
        ("GET", f"{API}/users/{victim['id']}", None),
        ("PATCH", f"{API}/users/{victim['id']}", {"version": 1, "full_name": "Hacked"}),
        ("POST", f"{API}/users/{victim['id']}/deactivate", {"version": 1}),
    ]:
        res = await client.request(method, url, headers=other_admin.headers, json=body)
        assert res.status_code == 404, (url, res.text)
        assert res.json()["detail"]["code"] == "NOT_FOUND"

    listing = (await client.get(f"{API}/users", headers=other_admin.headers)).json()
    assert {u["email"] for u in listing["items"]} == {other_admin.email}

    logs = (await client.get(f"{API}/audit-logs?page_size=100", headers=other_admin.headers)).json()
    assert logs["total"] > 0
    assert all(item["user_id"] in (other_admin.user_id, None) for item in logs["items"])


async def test_token_for_one_org_cannot_be_replayed_with_another_org_claim(
    client: AsyncClient, admin, other_admin
) -> None:
    import jwt

    from app.config import settings

    payload = jwt.decode(admin.access_token, options={"verify_signature": False})
    payload["org"] = other_admin.org_id
    forged = jwt.encode(payload, "attacker-does-not-know-the-key-0000000000", algorithm="HS256")
    res = await client.get(f"{API}/users", headers={"Authorization": f"Bearer {forged}"})
    assert res.status_code == 401
    # Even a correctly signed token is rejected if its org claim doesn't match the user.
    resigned = jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")
    res = await client.get(f"{API}/users", headers={"Authorization": f"Bearer {resigned}"})
    assert res.status_code == 401


# ── SEC-02: tenant isolation in the database (RLS) ───────────────────────────


def _app_conn() -> psycopg.Connection:
    host = OWNER_BASE.split("@", 1)[1]
    return psycopg.connect(f"postgresql://{APP_ROLE}:{APP_ROLE_PASSWORD}@{host}/{TEST_DB}")


async def test_rls_hides_rows_without_tenant_context(
    client: AsyncClient, admin, other_admin
) -> None:
    with _app_conn() as conn:
        assert conn.execute("SELECT count(*) FROM audit_logs").fetchone()[0] == 0
        conn.execute("SELECT set_config('app.org_id', %s, true)", (admin.org_id,))
        orgs = {r[0] for r in conn.execute("SELECT DISTINCT org_id::text FROM audit_logs")}
        assert orgs == {admin.org_id}
        conn.rollback()


async def test_rls_blocks_writes_into_another_tenant(
    client: AsyncClient, admin, other_admin
) -> None:
    with _app_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, true)", (admin.org_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO audit_logs (id, org_id, action, entity_type) "
                "VALUES (gen_random_uuid(), %s, 'x', 'y')",
                (other_admin.org_id,),
            )
        conn.rollback()


async def test_app_role_cannot_bypass_rls_or_alter_audit_log(client: AsyncClient, admin) -> None:
    with _app_conn() as conn:
        row = conn.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert row == (False, False)
        conn.execute("SELECT set_config('app.org_id', %s, true)", (admin.org_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE audit_logs SET action = 'tampered'")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM audit_logs")
        conn.rollback()


async def test_audit_log_is_append_only_even_for_owner(client: AsyncClient, admin) -> None:
    from tests.conftest import owner_conn

    with owner_conn() as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute("UPDATE audit_logs SET action = 'tampered'")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute("DELETE FROM audit_logs")
