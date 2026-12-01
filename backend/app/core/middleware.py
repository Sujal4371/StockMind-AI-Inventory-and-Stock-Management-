"""Pure-ASGI middleware: request ID, access logging, security headers.

Pure ASGI (not BaseHTTPMiddleware) so the request context is shared with the endpoint
and streaming responses are not buffered.
"""

from __future__ import annotations

import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.core.context import get_context, new_request_context
from app.core.ratelimit import client_ip_from

logger = logging.getLogger("stockmind.access")

_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_DOCS_PREFIXES = ("/api/docs", "/api/openapi.json")
_QUIET_PATHS = ("/health", "/health/ready")


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        incoming = headers.get("x-request-id", "")
        rid = incoming if _VALID_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        peer = scope["client"][0] if scope.get("client") else None
        new_request_context(
            rid, client_ip_from(peer, headers.get("x-forwarded-for")), headers.get("user-agent")
        )

        path: str = scope["path"]
        start = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                extra = [(b"x-request-id", rid.encode())]
                extra += _security_headers(path)
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if path not in _QUIET_PATHS:
                ctx = get_context()
                logger.info(
                    "%s %s -> %s",
                    scope["method"],
                    path,
                    status_holder["status"],
                    extra={
                        "http_method": scope["method"],
                        "path": path,
                        "status": status_holder["status"],
                        "duration_ms": round((time.perf_counter() - start) * 1000, 1),
                        "client_ip": ctx.get("client_ip"),
                    },
                )


def _security_headers(path: str) -> list[tuple[bytes, bytes]]:
    headers = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"cross-origin-opener-policy", b"same-origin"),
    ]
    if not path.startswith(_DOCS_PREFIXES):  # Swagger UI needs scripts/styles
        headers.append((b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
    if settings.APP_ENV == "production":
        headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
    return headers
