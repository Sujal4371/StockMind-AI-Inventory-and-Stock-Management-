"""Per-request context (request ID, tenant, user) shared by logging, audit and errors.

A single mutable dict is stored in the ContextVar at the start of each request, so values
set deep inside dependencies are visible to the outer middleware when it logs the request.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_request_ctx: ContextVar[dict[str, Any] | None] = ContextVar("request_ctx", default=None)


def new_request_context(
    request_id: str, client_ip: str | None, user_agent: str | None = None
) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "request_id": request_id,
        "client_ip": client_ip,
        "user_agent": user_agent,
        "org_id": None,
        "user_id": None,
    }
    _request_ctx.set(ctx)
    return ctx


def get_context() -> dict[str, Any]:
    ctx = _request_ctx.get()
    return ctx if ctx is not None else {}


def set_context_value(key: str, value: Any) -> None:
    ctx = _request_ctx.get()
    if ctx is None:
        ctx = {}
        _request_ctx.set(ctx)
    ctx[key] = value


def request_id() -> str | None:
    return get_context().get("request_id")
