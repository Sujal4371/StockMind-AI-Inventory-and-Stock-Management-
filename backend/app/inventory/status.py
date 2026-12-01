"""Stock status rules (FR-INV-11). Pure functions, shared by the API, alerts and SQL filters.

- EMPTY:        nothing on hand or reserved, and no stock policy for this warehouse: the
                item isn't stocked here (e.g. finished goods that pass through the plant
                store), so it isn't counted as out of stock
- OUT:          nothing available (available = on hand - reserved <= 0)
- BELOW_SAFETY: on hand < safety stock (safety stock > 0)
- LOW:          available <= reorder level (reorder level > 0)
- OK:           otherwise
The first rule that matches wins, in that order. A stock policy exists for the pair exactly
when reorder_level is not None (the column is NOT NULL, so an outer join gives NULL only
when there is no policy).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, case, literal

from app.inventory.schemas import BalanceStatus

ZERO = Decimal(0)


def is_low(available: Decimal, reorder_level: Decimal | None) -> bool:
    return reorder_level is not None and reorder_level > 0 and available <= reorder_level


def is_below_safety(on_hand: Decimal, safety_stock: Decimal | None) -> bool:
    return safety_stock is not None and safety_stock > 0 and on_hand < safety_stock


def balance_status(
    on_hand: Decimal,
    reserved: Decimal,
    reorder_level: Decimal | None = None,
    safety_stock: Decimal | None = None,
) -> BalanceStatus:
    available = on_hand - reserved
    if on_hand <= ZERO and reserved <= ZERO and reorder_level is None:
        return BalanceStatus.EMPTY
    if available <= ZERO:
        return BalanceStatus.OUT
    if is_below_safety(on_hand, safety_stock):
        return BalanceStatus.BELOW_SAFETY
    if is_low(available, reorder_level):
        return BalanceStatus.LOW
    return BalanceStatus.OK


def status_sql(
    on_hand: Any, reserved: Any, reorder_level: Any, safety_stock: Any
) -> ColumnElement[str]:
    """The same rules as a SQL CASE expression, for filtering and counting in the database."""
    available = on_hand - reserved
    return case(
        (
            and_(on_hand <= 0, reserved <= 0, reorder_level.is_(None)),
            literal(BalanceStatus.EMPTY.value),
        ),
        (available <= 0, literal(BalanceStatus.OUT.value)),
        (
            and_(safety_stock.is_not(None), safety_stock > 0, on_hand < safety_stock),
            literal(BalanceStatus.BELOW_SAFETY.value),
        ),
        (
            and_(reorder_level.is_not(None), reorder_level > 0, available <= reorder_level),
            literal(BalanceStatus.LOW.value),
        ),
        else_=literal(BalanceStatus.OK.value),
    )
