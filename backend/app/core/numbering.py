"""Human document numbers per tenant and year: PO-2026-00042, GRN-2026-00117, ...

The counter row is upserted and incremented in the caller's transaction, which also locks it
until commit; a rolled-back document gives its number back.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

PREFIXES = {
    "purchase_order": "PO",
    "goods_receipt": "GRN",
    "requisition": "PR",
    "quotation": "QT",
    "production_order": "MO",
}

_NEXT = text(
    """
    INSERT INTO document_sequences (org_id, doc_type, year, last_value)
    VALUES (:org_id, :doc_type, :year, 1)
    ON CONFLICT (org_id, doc_type, year)
    DO UPDATE SET last_value = document_sequences.last_value + 1
    RETURNING last_value
    """
)


async def next_number(
    db: AsyncSession, org_id: uuid.UUID, doc_type: str, on: date | None = None
) -> str:
    prefix = PREFIXES[doc_type]
    year = (on or date.today()).year
    value = (
        await db.execute(_NEXT, {"org_id": org_id, "doc_type": prefix, "year": year})
    ).scalar_one()
    return f"{prefix}-{year}-{value:05d}"
