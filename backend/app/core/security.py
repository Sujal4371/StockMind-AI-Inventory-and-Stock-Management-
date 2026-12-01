"""Password hashing (Argon2id), password policy, JWT access tokens, opaque tokens."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher

from app.config import settings
from app.core.errors import AppError
from app.core.password_policy import password_problem

# Argon2id for new hashes; bcrypt kept only to verify (and then upgrade) legacy hashes.
_password_hash = PasswordHash((Argon2Hasher(), BcryptHasher()))


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, hashed: str) -> tuple[bool, str | None]:
    """Return (valid, upgraded_hash). upgraded_hash is set when the stored hash should be
    replaced (legacy bcrypt, or outdated Argon2 parameters)."""
    try:
        return _password_hash.verify_and_update(password, hashed)
    except Exception:  # malformed hash, or bcrypt's 72-byte limit on legacy hashes
        return False, None


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def burn_password_check(password: str) -> None:
    """Spend the same work as a real check, so unknown emails can't be detected by timing."""
    verify_password(password, _dummy_hash())


def enforce_password_policy(password: str, email: str | None = None) -> None:
    problem = password_problem(password, email)
    if problem:
        raise AppError(400, "WEAK_PASSWORD", problem)


# ── JWT access tokens ─────────────────────────────────────────────────────────


class TokenError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code  # TOKEN_EXPIRED | INVALID_TOKEN


def create_access_token(
    user_id: uuid.UUID, org_id: uuid.UUID, role: str, session_id: uuid.UUID
) -> tuple[str, int]:
    now = datetime.now(UTC)
    ttl = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {
        "iss": settings.JWT_ISSUER,
        "sub": str(user_id),
        "org": str(org_id),
        "role": role,
        "sid": str(session_id),
        "typ": "access",
        "iat": now,
        "exp": now + ttl,
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, int(ttl.total_seconds())


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            issuer=settings.JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "org", "typ"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("TOKEN_EXPIRED") from exc
    except jwt.PyJWTError as exc:
        raise TokenError("INVALID_TOKEN") from exc
    if payload.get("typ") != "access":
        raise TokenError("INVALID_TOKEN")
    return payload


# ── Opaque tokens (refresh, password reset, CSRF) ─────────────────────────────


def new_opaque_token() -> str:
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_match(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a, b)  # type: ignore[arg-type]
