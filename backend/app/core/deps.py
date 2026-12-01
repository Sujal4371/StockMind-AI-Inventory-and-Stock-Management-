"""Request dependencies: authentication, CSRF, tenant binding, permissions, pagination."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.cookies import ACCESS_COOKIE, CSRF_COOKIE, CSRF_HEADER
from app.auth.models import User
from app.core.context import set_context_value
from app.core.errors import AppError
from app.core.permissions import Permission, UserRole, permissions_for
from app.core.ratelimit import limit_user
from app.core.security import TokenError, decode_access_token, tokens_match
from app.database import get_db, set_tenant

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass
class Principal:
    user: User
    session_id: uuid.UUID | None
    via_cookie: bool
    permissions: frozenset[Permission] = field(default_factory=frozenset)
    # Copied from `user` at creation: after a rollback (deadlock retry) the ORM object is
    # expired, and reading its attributes would need I/O. These stay valid.
    user_id: uuid.UUID = field(init=False)
    org_id: uuid.UUID = field(init=False)
    role: UserRole = field(init=False)

    def __post_init__(self) -> None:
        self.user_id = self.user.id
        self.org_id = self.user.org_id
        self.role = self.user.role

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions


def check_csrf(request: Request) -> None:
    """Double-submit check for cookie-authenticated, state-changing requests."""
    if request.method in SAFE_METHODS:
        return
    if not tokens_match(request.cookies.get(CSRF_COOKIE), request.headers.get(CSRF_HEADER)):
        raise AppError(403, "CSRF_FAILED", "Missing or invalid CSRF token.")


async def get_principal(
    request: Request, response: Response, db: AsyncSession = Depends(get_db)
) -> Principal:
    token: str | None = None
    via_cookie = False
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    elif request.cookies.get(ACCESS_COOKIE):
        token = request.cookies[ACCESS_COOKIE]
        via_cookie = True
    if not token:
        raise AppError(401, "NOT_AUTHENTICATED", "Authentication required.")

    try:
        payload = decode_access_token(token)
        user_id = uuid.UUID(payload["sub"])
        token_org = uuid.UUID(payload["org"])
        session_id = uuid.UUID(payload["sid"]) if payload.get("sid") else None
    except TokenError as exc:
        msg = "Access token expired." if exc.code == "TOKEN_EXPIRED" else "Invalid access token."
        raise AppError(401, exc.code, msg) from exc
    except (KeyError, ValueError) as exc:
        raise AppError(401, "INVALID_TOKEN", "Invalid access token.") from exc

    if via_cookie:
        check_csrf(request)

    user = await db.get(User, user_id)
    if user is None or not user.is_active or user.org_id != token_org:
        raise AppError(401, "INVALID_TOKEN", "Session is no longer valid.")

    await set_tenant(db, user.org_id)
    set_context_value("org_id", str(user.org_id))
    set_context_value("user_id", str(user.id))
    await limit_user(str(user.id), response)
    return Principal(
        user=user,
        session_id=session_id,
        via_cookie=via_cookie,
        permissions=permissions_for(user.role),
    )


def require_permission(*required: Permission):
    """Dependency factory: the principal must hold every listed permission."""

    async def _dependency(principal: Principal = Depends(get_principal)) -> Principal:
        missing = [p.value for p in required if not principal.has(p)]
        if missing:
            raise AppError(
                403,
                "INSUFFICIENT_PERMISSIONS",
                "You do not have permission to perform this action.",
                {"required": missing},
            )
        return principal

    return _dependency


class PageParams:
    def __init__(
        self,
        page: int = Query(1, ge=1, le=100_000),
        page_size: int = Query(20, ge=1, le=100),
    ) -> None:
        self.page = page
        self.page_size = page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size
