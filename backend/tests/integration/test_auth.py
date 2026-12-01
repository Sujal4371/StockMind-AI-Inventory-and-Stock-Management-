"""SEC-01 / SEC-04: registration, login, sessions, refresh rotation, logout, password reset."""

from __future__ import annotations

import logging
import re
import statistics
import time

import bcrypt
from httpx import AsyncClient

from tests.conftest import PASSWORD, login, owner_conn, register

API = "/api/v1"


async def test_register_body_mode_returns_tokens_and_admin(client: AsyncClient) -> None:
    s = await register(client, "Shree Textiles", "Asha@Example.com")
    assert s.user["email"] == "asha@example.com"  # normalised
    assert s.user["role"] == "admin"
    assert s.org["name"] == "Shree Textiles" and s.org["slug"].startswith("shree-textiles-")
    assert s.access_token and s.refresh_token


async def test_register_cookie_mode_sets_httponly_cookies_and_no_tokens(
    client: AsyncClient,
) -> None:
    res = await client.post(
        f"{API}/auth/register",
        json={
            "organization": {"name": "Cookie Mills"},
            "full_name": "Ravi Kumar",
            "email": "ravi@example.com",
            "password": PASSWORD,
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["access_token"] is None and body["refresh_token"] is None
    cookies = {c.split("=", 1)[0]: c for c in res.headers.get_list("set-cookie")}
    assert set(cookies) == {"sm_access", "sm_refresh", "sm_csrf"}
    assert "HttpOnly" in cookies["sm_access"] and "Path=/api" in cookies["sm_access"]
    assert "HttpOnly" in cookies["sm_refresh"] and "Path=/api/v1/auth" in cookies["sm_refresh"]
    assert "HttpOnly" not in cookies["sm_csrf"] and "Path=/" in cookies["sm_csrf"]
    assert all("samesite=lax" in c.lower() for c in cookies.values())
    me = await client.get(f"{API}/auth/me")  # cookies sent automatically
    assert me.status_code == 200 and me.json()["user"]["email"] == "ravi@example.com"


async def test_duplicate_email_is_rejected_case_insensitively(client: AsyncClient) -> None:
    await register(client, email="dup@example.com")
    res = await client.post(
        f"{API}/auth/register",
        json={
            "organization": {"name": "Other Org"},
            "full_name": "Someone",
            "email": "DUP@example.com",
            "password": PASSWORD,
        },
    )
    assert res.status_code == 409 and res.json()["detail"]["code"] == "EMAIL_EXISTS"


async def test_weak_password_and_validation_errors_use_error_envelope(client: AsyncClient) -> None:
    res = await client.post(
        f"{API}/auth/register",
        json={
            "organization": {"name": "Weak Org"},
            "full_name": "Weak",
            "email": "weak@example.com",
            "password": "password123",
        },
    )
    assert res.status_code == 400 and res.json()["detail"]["code"] == "WEAK_PASSWORD"

    res = await client.post(f"{API}/auth/register", json={"email": "not-an-email"})
    detail = res.json()["detail"]
    assert res.status_code == 400 and detail["code"] == "VALIDATION_ERROR"
    assert detail["request_id"] and detail["params"]["errors"]


async def test_login_success_and_failures(client: AsyncClient) -> None:
    s = await register(client, email="login@example.com")
    ok = await login(client, "LOGIN@example.com")
    assert ok.user_id == s.user_id

    wrong = await client.post(
        f"{API}/auth/login", json={"email": "login@example.com", "password": "Wrong-Password-1"}
    )
    unknown = await client.post(
        f"{API}/auth/login", json={"email": "nobody@example.com", "password": "Wrong-Password-1"}
    )
    for res in (wrong, unknown):
        assert res.status_code == 401
        assert res.json()["detail"]["code"] == "INVALID_CREDENTIALS"
    assert wrong.json()["detail"]["message"] == unknown.json()["detail"]["message"]


async def test_login_timing_does_not_reveal_unknown_emails(client: AsyncClient) -> None:
    await register(client, email="timing@example.com")

    async def median_seconds(email: str) -> float:
        samples = []
        for _ in range(7):
            start = time.perf_counter()
            await client.post(
                f"{API}/auth/login", json={"email": email, "password": "Nope-nope-123"}
            )
            samples.append(time.perf_counter() - start)
        return statistics.median(samples)

    known, unknown = await median_seconds("timing@example.com"), await median_seconds("ghost@x.com")
    assert 0.75 <= unknown / known <= 1.33, (known, unknown)


async def test_legacy_bcrypt_password_is_upgraded_on_login(client: AsyncClient) -> None:
    s = await register(client, email="legacy@example.com")
    legacy = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    with owner_conn() as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (legacy, s.user_id))
    await login(client, "legacy@example.com")
    with owner_conn() as conn:
        stored = conn.execute(
            "SELECT password_hash FROM users WHERE id = %s", (s.user_id,)
        ).fetchone()
    assert stored[0].startswith("$argon2id$")


async def test_me_requires_authentication(client: AsyncClient) -> None:
    res = await client.get(f"{API}/auth/me")
    assert res.status_code == 401 and res.json()["detail"]["code"] == "NOT_AUTHENTICATED"
    res = await client.get(f"{API}/auth/me", headers={"Authorization": "Bearer garbage"})
    assert res.status_code == 401 and res.json()["detail"]["code"] == "INVALID_TOKEN"


async def test_me_returns_permissions(client: AsyncClient, admin) -> None:
    body = (await client.get(f"{API}/auth/me", headers=admin.headers)).json()
    assert "users.manage" in body["permissions"] and body["organization"]["id"] == admin.org_id


async def test_refresh_rotates_and_detects_reuse(client: AsyncClient, admin) -> None:
    first = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin.refresh_token})
    assert first.status_code == 200
    rotated = first.json()["refresh_token"]
    assert rotated and rotated != admin.refresh_token
    assert (
        await client.get(
            f"{API}/auth/me", headers={"Authorization": f"Bearer {first.json()['access_token']}"}
        )
    ).status_code == 200

    # Presenting the old (rotated) token again = theft signal: the whole family is revoked.
    reuse = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin.refresh_token})
    assert reuse.status_code == 401 and reuse.json()["detail"]["code"] == "TOKEN_REUSED"
    after = await client.post(f"{API}/auth/refresh", json={"refresh_token": rotated})
    assert after.status_code == 401


async def test_refresh_rejects_unknown_and_expired_tokens(client: AsyncClient, admin) -> None:
    res = await client.post(f"{API}/auth/refresh", json={"refresh_token": "x" * 40})
    assert res.status_code == 401 and res.json()["detail"]["code"] == "INVALID_TOKEN"
    with owner_conn() as conn:
        conn.execute("UPDATE refresh_tokens SET expires_at = now() - interval '1 minute'")
    res = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin.refresh_token})
    assert res.status_code == 401 and res.json()["detail"]["code"] == "TOKEN_EXPIRED"


async def test_logout_revokes_refresh_token(client: AsyncClient, admin) -> None:
    res = await client.post(f"{API}/auth/logout", json={"refresh_token": admin.refresh_token})
    assert res.status_code == 204
    res = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin.refresh_token})
    assert res.status_code == 401


async def test_cookie_session_full_cycle(client: AsyncClient) -> None:
    """SEC-01 in browser mode: register → me → refresh (CSRF) → logout → refresh fails."""
    await client.post(
        f"{API}/auth/register",
        json={
            "organization": {"name": "Cycle Mills"},
            "full_name": "Cycle Admin",
            "email": "cycle@example.com",
            "password": PASSWORD,
        },
    )
    csrf = client.cookies.get("sm_csrf")
    old_refresh = client.cookies.get("sm_refresh")

    res = await client.post(f"{API}/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert res.status_code == 200 and res.json()["access_token"] is None
    assert client.cookies.get("sm_refresh") != old_refresh
    assert client.cookies.get("sm_csrf") == csrf  # stable across refresh

    res = await client.post(f"{API}/auth/logout", headers={"X-CSRF-Token": csrf})
    assert res.status_code == 204
    assert client.cookies.get("sm_refresh") is None
    res = await client.post(f"{API}/auth/refresh", json={"refresh_token": old_refresh})
    assert res.status_code == 401


async def test_inactive_user_cannot_login(client: AsyncClient, admin) -> None:
    from tests.conftest import create_user

    member = await create_user(client, admin, "inventory_manager", "inactive@example.com")
    res = await client.post(
        f"{API}/users/{member.user_id}/deactivate", headers=admin.headers, json={"version": 1}
    )
    assert res.status_code == 200
    res = await client.post(
        f"{API}/auth/login", json={"email": "inactive@example.com", "password": PASSWORD}
    )
    assert res.status_code == 403 and res.json()["detail"]["code"] == "ACCOUNT_INACTIVE"


async def test_password_reset_flow(client: AsyncClient, admin, caplog) -> None:
    caplog.set_level(logging.INFO, logger="stockmind.auth")
    res = await client.post(f"{API}/auth/password-reset/request", json={"email": admin.email})
    assert res.status_code == 202
    unknown = await client.post(
        f"{API}/auth/password-reset/request", json={"email": "nobody@example.com"}
    )
    assert unknown.status_code == 202 and unknown.json() == res.json()  # no enumeration

    match = re.search(r"reset-password\?token=(\S+)", caplog.text)
    assert match, "dev log should contain the reset link"
    token = match.group(1)

    with owner_conn() as conn:  # nothing secret is stored in the outbox; nothing was sent
        conn.execute("SELECT set_config('app.org_id', %s, false)", (admin.org_id,))  # FORCE RLS
        row = conn.execute("SELECT status, subject FROM outbox_messages").fetchone()
    assert row[0] == "suppressed" and token not in row[1]

    weak = await client.post(
        f"{API}/auth/password-reset/confirm", json={"token": token, "new_password": "password123"}
    )
    assert weak.status_code == 400 and weak.json()["detail"]["code"] == "WEAK_PASSWORD"

    ok = await client.post(
        f"{API}/auth/password-reset/confirm",
        json={"token": token, "new_password": "Brand-New-Loom-77"},
    )
    assert ok.status_code == 204
    again = await client.post(
        f"{API}/auth/password-reset/confirm",
        json={"token": token, "new_password": "Another-Loom-88!"},
    )
    assert again.status_code == 400 and again.json()["detail"]["code"] == "INVALID_RESET_TOKEN"

    # Existing sessions were revoked; the new password works, the old one doesn't.
    res = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin.refresh_token})
    assert res.status_code == 401
    await login(client, admin.email, "Brand-New-Loom-77")
    res = await client.post(f"{API}/auth/login", json={"email": admin.email, "password": PASSWORD})
    assert res.status_code == 401


async def test_completing_a_reset_invalidates_other_reset_links(
    client: AsyncClient, admin, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="stockmind.auth")
    for _ in range(2):
        res = await client.post(f"{API}/auth/password-reset/request", json={"email": admin.email})
        assert res.status_code == 202
    first, second = re.findall(r"reset-password\?token=(\S+)", caplog.text)[-2:]
    assert first != second

    ok = await client.post(
        f"{API}/auth/password-reset/confirm",
        json={"token": second, "new_password": "Brand-New-Loom-77"},
    )
    assert ok.status_code == 204
    stale = await client.post(
        f"{API}/auth/password-reset/confirm",
        json={"token": first, "new_password": "Attacker-Loom-99!"},
    )
    assert stale.status_code == 400 and stale.json()["detail"]["code"] == "INVALID_RESET_TOKEN"
    await login(client, admin.email, "Brand-New-Loom-77")
