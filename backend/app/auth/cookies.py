"""Session cookies.

- sm_access  (httpOnly, path /api)           short-lived JWT
- sm_refresh (httpOnly, path /api/v1/auth)   opaque rotating refresh token
- sm_csrf    (readable by JS, path /)        double-submit CSRF token; also tells the
                                             Next.js proxy that a session probably exists
"""

from __future__ import annotations

from fastapi import Response

from app.config import settings

ACCESS_COOKIE = "sm_access"
REFRESH_COOKIE = "sm_refresh"
CSRF_COOKIE = "sm_csrf"
CSRF_HEADER = "x-csrf-token"

ACCESS_PATH = "/api"
REFRESH_PATH = "/api/v1/auth"


def _common() -> dict[str, object]:
    return {
        "secure": settings.cookie_secure,
        "samesite": settings.COOKIE_SAMESITE,
        "domain": settings.COOKIE_DOMAIN,
    }


def set_session_cookies(
    response: Response, *, access: str, access_ttl: int, refresh: str, csrf: str
) -> None:
    refresh_ttl = settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400
    response.set_cookie(
        ACCESS_COOKIE, access, max_age=access_ttl, path=ACCESS_PATH, httponly=True, **_common()
    )  # type: ignore[arg-type]
    response.set_cookie(
        REFRESH_COOKIE, refresh, max_age=refresh_ttl, path=REFRESH_PATH, httponly=True, **_common()
    )  # type: ignore[arg-type]
    response.set_cookie(
        CSRF_COOKIE, csrf, max_age=refresh_ttl, path="/", httponly=False, **_common()
    )  # type: ignore[arg-type]


def clear_session_cookies(response: Response) -> None:
    for name, path in (
        (ACCESS_COOKIE, ACCESS_PATH),
        (REFRESH_COOKIE, REFRESH_PATH),
        (CSRF_COOKIE, "/"),
    ):
        response.delete_cookie(name, path=path, **_common())  # type: ignore[arg-type]
