"""Idempotency-Key support (Phase 1 §7.5).

The key row is inserted in the SAME transaction as the business change:
- first request: the row is inserted (in progress), work runs, the response is stored, commit.
- a retry after commit: the stored response is replayed (header Idempotent-Replayed: true).
- a concurrent duplicate: Postgres blocks its INSERT on the unique key until the first
  transaction finishes, then it sees the committed row and replays it.
- same key, different body: 409 IDEMPOTENCY_KEY_REUSED.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.platform.models import IdempotencyKey

KEY_HEADER = "idempotency-key"
TTL = timedelta(hours=24)
_VALID_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


def request_fingerprint(body: Any) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class IdempotencyClaim:
    key: str
    replay: JSONResponse | None = None


async def claim(
    db: AsyncSession,
    request: Request,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    body: Any,
    required: bool = False,
) -> IdempotencyClaim | None:
    key = request.headers.get(KEY_HEADER)
    if not key:
        if required:
            raise AppError(
                400, "IDEMPOTENCY_KEY_REQUIRED", "This request needs an Idempotency-Key header."
            )
        return None
    if not _VALID_KEY.match(key):
        raise AppError(
            400, "VALIDATION_ERROR", "Idempotency-Key must be 8–128 URL-safe characters."
        )

    fingerprint = request_fingerprint(body)
    stmt = (
        insert(IdempotencyKey)
        .values(
            org_id=org_id,
            user_id=user_id,
            key=key,
            method=request.method,
            path=request.url.path,
            request_hash=fingerprint,
            expires_at=datetime.now(UTC) + TTL,
        )
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.key)
    )
    inserted = (await db.execute(stmt)).scalar_one_or_none()
    if inserted is not None:
        return IdempotencyClaim(key=key)

    existing = (
        await db.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.org_id == org_id,
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.key == key,
            )
        )
    ).scalar_one()
    same_request = (
        existing.request_hash == fingerprint
        and existing.method == request.method
        and existing.path == request.url.path
    )
    if not same_request:
        raise AppError(
            409,
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was already used for a different request.",
        )
    if existing.status_code is None:  # only possible within the same transaction
        raise AppError(409, "IDEMPOTENCY_IN_PROGRESS", "The original request is still in progress.")
    return IdempotencyClaim(
        key=key,
        replay=JSONResponse(
            existing.response,
            status_code=existing.status_code,
            headers={"Idempotent-Replayed": "true"},
        ),
    )


async def store_response(
    db: AsyncSession,
    claim_: IdempotencyClaim | None,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    status_code: int,
    body: Any,
) -> None:
    if claim_ is None:
        return
    row = await db.get(IdempotencyKey, (org_id, user_id, claim_.key))
    if row is not None:
        row.status_code = status_code
        row.response = body
