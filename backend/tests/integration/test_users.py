"""User administration, idempotency (SEC-09 mechanism), optimistic concurrency, guards."""

from __future__ import annotations

from httpx import AsyncClient

from tests.conftest import PASSWORD, create_user, login

API = "/api/v1"


async def test_create_list_get_update_user(client: AsyncClient, admin) -> None:
    res = await client.post(
        f"{API}/users",
        headers=admin.headers,
        json={
            "email": "Store@Example.com",
            "full_name": "Store Keeper",
            "role": "inventory_manager",
            "password": PASSWORD,
        },
    )
    assert res.status_code == 201, res.text
    user = res.json()
    assert user["email"] == "store@example.com" and user["version"] == 1

    listing = (await client.get(f"{API}/users?q=keeper", headers=admin.headers)).json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == user["id"]
    assert (await client.get(f"{API}/users?role=admin", headers=admin.headers)).json()["total"] == 1

    res = await client.patch(
        f"{API}/users/{user['id']}",
        headers=admin.headers,
        json={"version": 1, "role": "procurement_manager"},
    )
    assert res.status_code == 200 and res.json()["role"] == "procurement_manager"
    assert res.json()["version"] == 2

    stale = await client.patch(
        f"{API}/users/{user['id']}",
        headers=admin.headers,
        json={"version": 1, "full_name": "Too Late"},
    )
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "VERSION_CONFLICT"
    assert stale.json()["detail"]["params"]["current_version"] == 2


async def test_create_user_idempotency(client: AsyncClient, admin) -> None:
    body = {
        "email": "idem@example.com",
        "full_name": "Idem User",
        "role": "business_owner",
        "password": PASSWORD,
    }
    headers = {**admin.headers, "Idempotency-Key": "create-user-0001"}
    first = await client.post(f"{API}/users", headers=headers, json=body)
    replay = await client.post(f"{API}/users", headers=headers, json=body)
    assert first.status_code == replay.status_code == 201
    assert replay.headers.get("idempotent-replayed") == "true"
    assert replay.json() == first.json()
    assert (await client.get(f"{API}/users?q=idem", headers=admin.headers)).json()["total"] == 1

    reused = await client.post(f"{API}/users", headers=headers, json={**body, "full_name": "Other"})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    bad = await client.post(
        f"{API}/users", headers={**admin.headers, "Idempotency-Key": "x"}, json=body
    )
    assert bad.status_code == 400


async def test_last_admin_and_self_deactivation_guards(client: AsyncClient, admin) -> None:
    res = await client.patch(
        f"{API}/users/{admin.user_id}",
        headers=admin.headers,
        json={"version": 1, "role": "business_owner"},
    )
    assert res.status_code == 409 and res.json()["detail"]["code"] == "LAST_ADMIN"
    res = await client.post(
        f"{API}/users/{admin.user_id}/deactivate", headers=admin.headers, json={"version": 1}
    )
    assert res.status_code == 409 and res.json()["detail"]["code"] == "CANNOT_DEACTIVATE_SELF"


async def test_deactivation_revokes_access_and_sessions(client: AsyncClient, admin) -> None:
    member = await create_user(client, admin, "production_manager")
    assert (await client.get(f"{API}/auth/me", headers=member.headers)).status_code == 200

    res = await client.post(
        f"{API}/users/{member.user_id}/deactivate", headers=admin.headers, json={"version": 1}
    )
    assert res.status_code == 200 and res.json()["is_active"] is False
    assert (await client.get(f"{API}/auth/me", headers=member.headers)).status_code == 401
    refresh = await client.post(f"{API}/auth/refresh", json={"refresh_token": member.refresh_token})
    assert refresh.status_code == 401

    res = await client.post(
        f"{API}/users/{member.user_id}/reactivate", headers=admin.headers, json={"version": 2}
    )
    assert res.status_code == 200 and res.json()["is_active"] is True
    await login(client, member.email)


async def test_role_change_revokes_refresh_tokens(client: AsyncClient, admin) -> None:
    member = await create_user(client, admin, "inventory_manager")
    await client.patch(
        f"{API}/users/{member.user_id}",
        headers=admin.headers,
        json={"version": 1, "role": "business_owner"},
    )
    res = await client.post(f"{API}/auth/refresh", json={"refresh_token": member.refresh_token})
    assert res.status_code == 401
    fresh = await login(client, member.email)
    me = (await client.get(f"{API}/auth/me", headers=fresh.headers)).json()
    assert "po.approve.high_value" in me["permissions"]


async def test_duplicate_email_across_orgs_is_rejected(
    client: AsyncClient, admin, other_admin
) -> None:
    """Fix for audit finding A-07: one email can never exist in two organisations."""
    res = await client.post(
        f"{API}/users",
        headers=other_admin.headers,
        json={
            "email": admin.email.upper(),
            "full_name": "Clash",
            "role": "admin",
            "password": PASSWORD,
        },
    )
    assert res.status_code == 409 and res.json()["detail"]["code"] == "EMAIL_EXISTS"


async def test_directory_shows_names_to_everyone_in_the_org_only(
    client: AsyncClient, admin, other_admin
) -> None:
    owner = await create_user(client, admin, "business_owner")
    gone = await create_user(client, admin, "inventory_manager")
    res = await client.post(
        f"{API}/users/{gone.user_id}/deactivate", headers=admin.headers, json={"version": 1}
    )
    assert res.status_code == 200, res.text
    assert (await client.get(f"{API}/users", headers=owner.headers)).status_code == 403
    directory = (await client.get(f"{API}/users/directory", headers=owner.headers)).json()
    assert {u["id"] for u in directory} == {admin.user_id, owner.user_id, gone.user_id}
    assert set(directory[0]) == {"id", "full_name", "role", "is_active"}  # no emails
    assert next(u for u in directory if u["id"] == gone.user_id)["is_active"] is False
    theirs = (await client.get(f"{API}/users/directory", headers=other_admin.headers)).json()
    assert [u["id"] for u in theirs] == [other_admin.user_id]
