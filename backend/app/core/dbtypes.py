"""Shared column types and helpers for ORM models (Phase 1 §7.1 conventions).

- Quantities: NUMERIC(18,4) in the item's base unit.
- Unit prices and unit costs: NUMERIC(18,4) INR per base unit (a price per bag converted
  to per kg needs more than 2 decimals to stay exact enough).
- Money totals: NUMERIC(18,2) INR.
- Conversion factors: NUMERIC(18,6).
- Percentages: NUMERIC(6,3).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import DateTime, Enum, ForeignKey, Numeric, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core import clock

QTY = Numeric(18, 4)
PRICE = Numeric(18, 4)
MONEY = Numeric(18, 2)
FACTOR = Numeric(18, 6)
PCT = Numeric(6, 3)

Q4 = Decimal("0.0001")
M2 = Decimal("0.01")


def q4(value: Decimal | int | str) -> Decimal:
    """Round a quantity (or unit price) to 4 decimals, half up."""
    return Decimal(value).quantize(Q4, rounding=ROUND_HALF_UP)


def m2(value: Decimal | int | str) -> Decimal:
    """Round a money amount to 2 decimals, half up."""
    return Decimal(value).quantize(M2, rounding=ROUND_HALF_UP)


def pg_enum(cls: type[enum.Enum], name: str) -> Enum:
    """A native Postgres enum that stores the members' values (not their names)."""
    return Enum(cls, name=name, values_callable=lambda c: [m.value for m in c])


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"))


# Timestamps come from the shared clock: the wall clock in normal use, the simulated moment while
# the synthetic history is generated (so a 2024 purchase order isn't stamped with the day the
# seed ran). The server default still covers rows inserted with plain SQL.
def created_at_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), default=clock.now)


def updated_at_col() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), server_default=func.now(), default=clock.now, onupdate=clock.now
    )


class DataSource(enum.StrEnum):
    """Where a record came from. Synthetic rows are labelled in the UI (Phase 1 §6.6)."""

    MANUAL = "manual"
    IMPORT = "import"
    SYNTHETIC = "synthetic"


data_source_enum = pg_enum(DataSource, "data_source")
