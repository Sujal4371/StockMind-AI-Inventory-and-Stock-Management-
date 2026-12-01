"""API number types (Phase 1 §8.1): quantities and money travel as fixed-decimal JSON strings.

Input accepts a JSON string or number ("150", 150, "150.5000"); more decimals than allowed
is a validation error rather than silent rounding. Output is always a string with a fixed
number of decimals, e.g. "150.0000" and "200000.00", so clients never see float drift.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from pydantic import Field, PlainSerializer


def _fixed(places: int) -> PlainSerializer:
    def serialize(value: Decimal) -> str:
        return f"{value:.{places}f}"

    return PlainSerializer(serialize, return_type=str, when_used="json")


# Quantities in an item's base unit.
Quantity = Annotated[Decimal, Field(max_digits=18, decimal_places=4), _fixed(4)]
NonNegativeQuantity = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4), _fixed(4)]
PositiveQuantity = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=4), _fixed(4)]

# INR per unit (4 decimals) and INR totals (2 decimals).
UnitPrice = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4), _fixed(4)]
Money = Annotated[Decimal, Field(max_digits=18, decimal_places=2), _fixed(2)]

# Conversion factors (base units per alternative unit) and percentages.
Factor = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=6), _fixed(6)]
Percent = Annotated[Decimal, Field(ge=0, lt=100, max_digits=6, decimal_places=3), _fixed(3)]
