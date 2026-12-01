"""Unit tests: passwords, password policy, JWT, opaque tokens, client IP, permissions, config."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
import pytest
from pydantic import ValidationError

from app.config import DEFAULT_SECRET, Settings, settings
from app.core.errors import AppError
from app.core.password_policy import password_problem
from app.core.permissions import ROLE_PERMISSIONS, Permission, UserRole
from app.core.ratelimit import client_ip_from
from app.core.security import (
    TokenError,
    create_access_token,
    decode_access_token,
    enforce_password_policy,
    hash_password,
    hash_token,
    tokens_match,
    verify_password,
)

# ── Passwords ─────────────────────────────────────────────────────────────────


def test_hash_is_argon2id_and_verifies() -> None:
    hashed = hash_password("Loom-Shuttle-42!")
    assert hashed.startswith("$argon2id$")
    assert verify_password("Loom-Shuttle-42!", hashed) == (True, None)
    assert verify_password("wrong-password-1", hashed)[0] is False


def test_legacy_bcrypt_hash_verifies_and_is_upgraded() -> None:
    legacy = bcrypt.hashpw(b"Legacy-Password-9", bcrypt.gensalt(4)).decode()
    ok, upgraded = verify_password("Legacy-Password-9", legacy)
    assert ok is True
    assert upgraded is not None and upgraded.startswith("$argon2id$")


def test_verify_never_raises_on_long_password_or_garbage_hash() -> None:
    legacy = bcrypt.hashpw(b"short-password-1", bcrypt.gensalt(4)).decode()
    assert verify_password("x" * 100, legacy) == (False, None)  # bcrypt's 72-byte limit
    assert verify_password("anything-at-all", "not-a-hash") == (False, None)


@pytest.mark.parametrize(
    ("password", "fragment"),
    [
        ("short1!", "at least 10"),
        ("x" * 129, "at most 128"),
        ("Password123", "too common"),
        ("aaaaaaaaaaaa", "repeated"),
        ("ababababab", "repeated"),
        ("asha.rao-is-me-2026", "email name"),
    ],
)
def test_password_policy_rejects(password: str, fragment: str) -> None:
    problem = password_problem(password, "asha.rao@example.com")
    assert problem is not None and fragment in problem


def test_password_policy_accepts_reasonable_password() -> None:
    assert password_problem("Loom-Shuttle-42!", "asha@example.com") is None
    with pytest.raises(AppError) as exc:
        enforce_password_policy("password123")
    assert exc.value.code == "WEAK_PASSWORD" and exc.value.status_code == 400


# ── JWT ───────────────────────────────────────────────────────────────────────


def test_access_token_round_trip() -> None:
    uid, org, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token, ttl = create_access_token(uid, org, "admin", sid)
    assert ttl == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    payload = decode_access_token(token)
    assert payload["sub"] == str(uid) and payload["org"] == str(org) and payload["sid"] == str(sid)


def _forge(**overrides: object) -> str:
    now = datetime.now(UTC)
    payload = {
        "iss": settings.JWT_ISSUER,
        "sub": str(uuid.uuid4()),
        "org": str(uuid.uuid4()),
        "typ": "access",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    payload.update(overrides)
    key = str(payload.pop("_key", settings.SECRET_KEY))
    return jwt.encode(payload, key, algorithm="HS256")


@pytest.mark.parametrize(
    ("token_kwargs", "code"),
    [
        ({"exp": datetime.now(UTC) - timedelta(seconds=1)}, "TOKEN_EXPIRED"),
        ({"typ": "refresh"}, "INVALID_TOKEN"),
        ({"_key": "some-other-secret-key-of-enough-length-000"}, "INVALID_TOKEN"),
        ({"iss": "someone-else"}, "INVALID_TOKEN"),
    ],
)
def test_access_token_rejections(token_kwargs: dict[str, object], code: str) -> None:
    with pytest.raises(TokenError) as exc:
        decode_access_token(_forge(**token_kwargs))
    assert exc.value.code == code


def test_alg_none_token_rejected() -> None:
    unsigned = jwt.encode(
        {"sub": "x", "org": "y", "typ": "access", "iat": 1, "exp": 9999999999},
        key=None,
        algorithm="none",
    )
    with pytest.raises(TokenError):
        decode_access_token(unsigned)


def test_opaque_token_helpers() -> None:
    assert len(hash_token("abc")) == 64 and hash_token("abc") == hash_token("abc")
    assert tokens_match("same", "same") and not tokens_match("a", "b")
    assert not tokens_match(None, None) and not tokens_match("", "")


# ── Client IP (rate-limit identity) ───────────────────────────────────────────


def test_forwarded_for_ignored_from_untrusted_peer() -> None:
    assert client_ip_from("203.0.113.7", "1.2.3.4") == "203.0.113.7"


def test_forwarded_for_used_from_trusted_proxy() -> None:
    assert client_ip_from("127.0.0.1", "198.51.100.20") == "198.51.100.20"
    # A client-supplied spoof is to the LEFT of the real address appended by the proxy.
    assert client_ip_from("127.0.0.1", "1.1.1.1, 198.51.100.20") == "198.51.100.20"
    assert client_ip_from("127.0.0.1", "not-an-ip") == "127.0.0.1"
    assert client_ip_from("127.0.0.1", None) == "127.0.0.1"


# ── Permission matrix (Phase 1 §2.3) ──────────────────────────────────────────


def test_admin_has_every_permission() -> None:
    assert ROLE_PERMISSIONS[UserRole.ADMIN] == frozenset(Permission)


@pytest.mark.parametrize(
    ("role", "allowed", "denied"),
    [
        (
            UserRole.INVENTORY_MANAGER,
            {"grn.post", "stock.adjust", "items.write"},
            {"users.manage", "po.approve", "suppliers.write", "audit.read"},
        ),
        (
            UserRole.PROCUREMENT_MANAGER,
            {"po.approve", "suppliers.write", "opt.run"},
            {"po.approve.high_value", "grn.post", "users.manage"},
        ),
        (
            UserRole.PRODUCTION_MANAGER,
            {"production.write", "stock.post.production", "sim.run"},
            {"stock.post", "stock.adjust", "po.create"},
        ),
        (
            UserRole.BUSINESS_OWNER,
            {"po.approve.high_value", "audit.read", "analytics.finance"},
            {"users.manage", "org.settings.manage", "stock.post", "items.write"},
        ),
    ],
)
def test_role_matrix(role: UserRole, allowed: set[str], denied: set[str]) -> None:
    perms = {p.value for p in ROLE_PERMISSIONS[role]}
    assert allowed <= perms
    assert not (denied & perms)


def test_every_role_can_read_and_simulate() -> None:
    for role in UserRole:
        assert {"items.read", "sim.run", "copilot.use"} <= {p.value for p in ROLE_PERMISSIONS[role]}


# ── Configuration safety (SEC-08) ─────────────────────────────────────────────


def test_production_refuses_default_secret() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(APP_ENV="production", SECRET_KEY=DEFAULT_SECRET, APP_DB_PASSWORD="x" * 20)


def test_production_refuses_short_secret_and_insecure_cookies() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        Settings(
            APP_ENV="production", SECRET_KEY="k" * 40, COOKIE_SECURE=False, APP_DB_PASSWORD="x" * 20
        )
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(APP_ENV="production", SECRET_KEY="short", APP_DB_PASSWORD="x" * 20)


def test_production_with_safe_config_starts() -> None:
    s = Settings(APP_ENV="production", SECRET_KEY="k" * 40, APP_DB_PASSWORD="x" * 20)
    assert s.cookie_secure is True


def test_dev_cookies_not_secure_by_default() -> None:
    assert Settings(APP_ENV="development").cookie_secure is False
