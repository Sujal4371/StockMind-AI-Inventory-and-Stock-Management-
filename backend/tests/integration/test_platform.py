"""SEC-05 rate limiting, SEC-06 CSRF, SEC-07 audit API, settings, health, errors, headers."""

from __future__ import annotations

import pytest
from fastapi import APIRouter
from httpx import AsyncClient

from app.config import settings
from tests.conftest import PASSWORD, make_client, register

API = "/api/v1"


# ── SEC-06: CSRF on cookie sessions ───────────────────────────────────────────


async def _cookie_session(client: AsyncClient) -> str:
    res = await client.post(
        f"{API}/auth/register",
        json={
            "organization": {"name": "Csrf Mills"},
            "full_name": "Csrf Admin",
            "email": "csrf@example.com",
            "password": PASSWORD,
        },
    )
    assert res.status_code == 201
    return client.cookies["sm_csrf"]


async def test_cookie_mutation_requires_csrf_header(client: AsyncClient) -> None:
    csrf = await _cookie_session(client)
    assert (await client.get(f"{API}/settings")).status_code == 200  # safe method: no token needed

    res = await client.patch(f"{API}/settings", json={"version": 1, "firm_fence_days": 7})
    assert res.status_code == 403 and res.json()["detail"]["code"] == "CSRF_FAILED"
    res = await client.patch(
        f"{API}/settings",
        json={"version": 1, "firm_fence_days": 7},
        headers={"X-CSRF-Token": "wrong-token-value"},
    )
    assert res.status_code == 403
    res = await client.patch(
        f"{API}/settings", json={"version": 1, "firm_fence_days": 7}, headers={"X-CSRF-Token": csrf}
    )
    assert res.status_code == 200 and res.json()["settings"]["firm_fence_days"] == 7


async def test_cookie_refresh_and_logout_require_csrf(client: AsyncClient) -> None:
    await _cookie_session(client)
    assert (await client.post(f"{API}/auth/refresh")).status_code == 403
    assert (await client.post(f"{API}/auth/logout")).status_code == 403


async def test_bearer_requests_do_not_need_csrf(client: AsyncClient, admin) -> None:
    res = await client.patch(
        f"{API}/settings", headers=admin.headers, json={"version": 1, "firm_fence_days": 21}
    )
    assert res.status_code == 200


# ── SEC-05: rate limiting ─────────────────────────────────────────────────────


@pytest.fixture
def tight_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_AUTH_PER_MINUTE", 10)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_ACCOUNT", 5)
    monkeypatch.setattr(settings, "RATE_LIMIT_API_PER_MINUTE", 3)


async def _bad_login(client: AsyncClient, email: str, xff: str | None = None) -> int:
    headers = {"X-Forwarded-For": xff} if xff else {}
    res = await client.post(
        f"{API}/auth/login", headers=headers, json={"email": email, "password": "Wrong-Password-1"}
    )
    if res.status_code == 429:
        assert int(res.headers["Retry-After"]) >= 1
        assert res.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"
    return res.status_code


async def test_login_limited_per_ip(tight_limits) -> None:
    async with make_client("203.0.113.10") as c:
        codes = [await _bad_login(c, f"user{i}@example.com") for i in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429


async def test_spoofed_forwarded_for_from_untrusted_peer_is_ignored(tight_limits) -> None:
    async with make_client("203.0.113.11") as c:
        codes = [await _bad_login(c, f"u{i}@example.com", xff=f"10.0.0.{i}") for i in range(11)]
    assert codes[10] == 429


async def test_trusted_proxy_forwarded_for_is_honoured(tight_limits) -> None:
    async with make_client("127.0.0.1") as c:  # 127.0.0.1 is a configured trusted proxy
        codes = [await _bad_login(c, f"v{i}@example.com", xff=f"198.51.100.{i}") for i in range(12)]
    assert 429 not in codes  # every request came from a different real client


async def test_login_limited_per_account_across_ips(tight_limits) -> None:
    codes = []
    for i in range(6):
        async with make_client(f"192.0.2.{i + 1}") as c:
            codes.append(await _bad_login(c, "target@example.com"))
    assert codes[:5] == [401] * 5 and codes[5] == 429


async def test_api_limited_per_user(client: AsyncClient, admin, tight_limits) -> None:
    res = await client.get(f"{API}/auth/me", headers=admin.headers)
    assert res.headers["X-RateLimit-Limit"] == "3" and res.headers["X-RateLimit-Remaining"] == "2"
    await client.get(f"{API}/auth/me", headers=admin.headers)
    await client.get(f"{API}/auth/me", headers=admin.headers)
    res = await client.get(f"{API}/auth/me", headers=admin.headers)
    assert res.status_code == 429


async def test_rate_limiter_fails_open_when_redis_is_down(
    client: AsyncClient, admin, monkeypatch
) -> None:
    from app.core import ratelimit

    def broken():
        raise ConnectionError("redis down")

    monkeypatch.setattr(ratelimit, "get_redis", broken)
    assert (await client.get(f"{API}/auth/me", headers=admin.headers)).status_code == 200


# ── SEC-07: audit trail via the API ───────────────────────────────────────────


async def test_audit_log_records_auth_and_admin_actions(client: AsyncClient, admin) -> None:
    await client.post(f"{API}/auth/login", json={"email": admin.email, "password": "Bad-pass-0001"})
    await client.patch(
        f"{API}/settings",
        headers=admin.headers,
        json={"version": 1, "po_approval_threshold_inr": "750000.00"},
    )
    logs = (await client.get(f"{API}/audit-logs?page_size=50", headers=admin.headers)).json()
    actions = [i["action"] for i in logs["items"]]
    assert {"auth.register", "auth.login_failed", "settings.update"} <= set(actions)
    change = next(i for i in logs["items"] if i["action"] == "settings.update")
    assert change["before"]["po_approval_threshold_inr"] == "500000.00"
    assert change["after"]["po_approval_threshold_inr"] == "750000.00"
    assert change["request_id"] and change["ip"]

    filtered = (
        await client.get(f"{API}/audit-logs?action=settings.update", headers=admin.headers)
    ).json()
    assert filtered["total"] == 1


# ── Organisation settings ─────────────────────────────────────────────────────


async def test_settings_defaults_update_and_validation(client: AsyncClient, admin) -> None:
    res = (await client.get(f"{API}/settings", headers=admin.headers)).json()
    assert res["version"] == 1
    assert res["settings"] == {
        "po_approval_threshold_inr": "500000.00",
        "over_receipt_tolerance_pct": "0.00",
        "allow_self_approval": False,
        "working_days": [1, 2, 3, 4, 5, 6],
        "timezone": "Asia/Kolkata",
        "firm_fence_days": 14,
    }
    res = await client.patch(
        f"{API}/settings",
        headers=admin.headers,
        json={"version": 1, "working_days": [6, 1, 2, 3, 4, 5, 7]},
    )
    assert res.status_code == 200 and res.json()["settings"]["working_days"] == [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
    ]
    assert res.json()["version"] == 2

    for bad in (
        {"timezone": "Mars/Olympus"},
        {"working_days": [0, 8]},
        {"over_receipt_tolerance_pct": "50"},
    ):
        res = await client.patch(
            f"{API}/settings", headers=admin.headers, json={"version": 2, **bad}
        )
        assert res.status_code == 400, bad
        assert res.json()["detail"]["code"] == "VALIDATION_ERROR"

    stale = await client.patch(
        f"{API}/settings", headers=admin.headers, json={"version": 1, "firm_fence_days": 3}
    )
    assert stale.status_code == 409


# ── Health, request IDs, headers, error envelope ──────────────────────────────


async def test_health_endpoints(client: AsyncClient) -> None:
    assert (await client.get("/health")).json()["status"] == "ok"
    ready = (await client.get("/health/ready")).json()
    assert ready["status"] == "ok" and ready["checks"] == {"database": "ok", "redis": "ok"}


async def test_readiness_does_not_leak_error_details(client: AsyncClient, monkeypatch) -> None:
    from app.core import redis as redis_module

    class Down:
        async def ping(self):
            raise ConnectionError("redis://secret-host:6379 refused")

    monkeypatch.setattr("app.main.get_redis", lambda: Down())
    res = await client.get("/health/ready")
    assert res.status_code == 200 and res.json()["status"] == "degraded"
    assert "secret-host" not in res.text
    assert redis_module  # imported for clarity: the real client is untouched


async def test_request_id_and_security_headers(client: AsyncClient) -> None:
    res = await client.get("/health", headers={"X-Request-ID": "abc12345-req"})
    assert res.headers["x-request-id"] == "abc12345-req"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in res.headers["content-security-policy"]
    generated = await client.get("/health", headers={"X-Request-ID": "bad id with spaces"})
    assert generated.headers["x-request-id"] != "bad id with spaces"


async def test_unknown_route_and_unhandled_error_use_envelope() -> None:
    from httpx import ASGITransport

    from app.main import create_app

    async with make_client() as c:
        res = await c.get(f"{API}/does-not-exist")
        assert res.status_code == 404 and res.json()["detail"]["code"] == "NOT_FOUND"

    app = create_app()  # a private app instance, so the global one is left untouched
    boom = APIRouter()

    @boom.get("/__boom")
    async def _boom() -> None:
        raise RuntimeError("database password is hunter2")

    app.include_router(boom)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        res = await c.get("/__boom")
    assert res.status_code == 500
    assert res.json()["detail"]["code"] == "INTERNAL_ERROR"
    assert "hunter2" not in res.text


async def test_openapi_and_docs_available_in_dev(client: AsyncClient) -> None:
    spec = (await client.get("/api/openapi.json")).json()
    assert "/api/v1/auth/login" in spec["paths"] and "/api/v1/users" in spec["paths"]
    assert (await client.get("/api/docs")).status_code == 200


async def test_register_twice_same_org_name_gets_distinct_slugs(client: AsyncClient) -> None:
    a = await register(client, "Same Name Mills")
    b = await register(client, "Same Name Mills")
    assert a.org["slug"] != b.org["slug"]
