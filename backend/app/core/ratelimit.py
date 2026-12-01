"""Redis fixed-window rate limiting, and trustworthy client-IP resolution.

X-Forwarded-For is honoured only when the direct peer is a configured trusted proxy
(the Next.js server in Docker). The client IP is the right-most address in the chain that
is not itself a trusted proxy, so a client cannot spoof its IP by sending the header.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from ipaddress import ip_address

from fastapi import Request, Response

from app.config import settings
from app.core.errors import AppError
from app.core.redis import get_redis

logger = logging.getLogger("stockmind.ratelimit")


def _is_trusted(ip: str) -> bool:
    try:
        addr = ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in settings.trusted_proxy_networks)


def client_ip_from(peer: str | None, forwarded_for: str | None) -> str | None:
    if not peer or not _is_trusted(peer) or not forwarded_for:
        return peer
    chain = [part.strip() for part in forwarded_for.split(",") if part.strip()]
    for candidate in reversed(chain):
        try:
            ip_address(candidate)
        except ValueError:
            return peer  # malformed header: fall back to the peer
        if not _is_trusted(candidate):
            return candidate
    return chain[0] if chain else peer


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else None
    return client_ip_from(peer, request.headers.get("x-forwarded-for")) or "unknown"


@dataclass
class LimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int


async def hit(bucket: str, identity: str, limit: int, window_seconds: int) -> LimitResult:
    """Count one event; fail open (allow) if Redis is unavailable and RATE_LIMIT_FAIL_OPEN."""
    if not settings.RATE_LIMIT_ENABLED:
        return LimitResult(True, limit, limit, 0)
    now = int(time.time())
    window = now // window_seconds
    key = f"rl:{bucket}:{identity}:{window}"
    try:
        redis = get_redis()
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds + 5)
            count, _ = await pipe.execute()
    except Exception as exc:
        logger.warning(
            "Rate limiter unavailable (%s); failing %s",
            type(exc).__name__,
            "open" if settings.RATE_LIMIT_FAIL_OPEN else "closed",
        )
        if settings.RATE_LIMIT_FAIL_OPEN:
            return LimitResult(True, limit, limit, 0)
        raise AppError(503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.") from exc
    retry_after = (window + 1) * window_seconds - now
    return LimitResult(count <= limit, limit, max(0, limit - count), max(1, retry_after))


def raise_if_limited(result: LimitResult) -> None:
    if not result.allowed:
        raise AppError(
            429,
            "RATE_LIMIT_EXCEEDED",
            f"Too many requests. Try again in {result.retry_after} seconds.",
            headers={"Retry-After": str(result.retry_after)},
        )


def account_key(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]


# ── FastAPI dependencies ──────────────────────────────────────────────────────


async def limit_auth_by_ip(request: Request) -> None:
    raise_if_limited(
        await hit("auth-ip", client_ip(request), settings.RATE_LIMIT_AUTH_PER_MINUTE, 60)
    )


async def limit_refresh_by_ip(request: Request) -> None:
    raise_if_limited(
        await hit("refresh-ip", client_ip(request), settings.RATE_LIMIT_REFRESH_PER_MINUTE, 60)
    )


async def limit_user(user_id: str, response: Response) -> None:
    result = await hit("api-user", user_id, settings.RATE_LIMIT_API_PER_MINUTE, 60)
    raise_if_limited(result)
    response.headers["X-RateLimit-Limit"] = str(result.limit)
    response.headers["X-RateLimit-Remaining"] = str(result.remaining)
