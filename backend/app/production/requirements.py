"""Material requirement arithmetic (Phase 1 §6.3), kept free of I/O so it can be unit-tested
and reused by the Digital Twin later.

Definitions, all in the component's base unit:
  per-unit need   = qty_per_output / bom.output_quantity × (1 + scrap_pct / 100)
  gross           = order quantity × per-unit need
  still needed    = gross − already issued (never below zero)
  shortfall now   = still needed − reserved for this order − free stock
  net requirement = shortfall now − scheduled receipts due by the planned start
Negative inputs (free stock can't be negative, but a bad import could make scheduled
receipts look negative) never *reduce* a requirement.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from app.core.dbtypes import q4

ZERO = Decimal(0)
Q6 = Decimal("0.000001")


def per_unit_need(qty_per_output: Decimal, output_quantity: Decimal, scrap_pct: Decimal) -> Decimal:
    if output_quantity <= 0:
        raise ValueError("output_quantity must be positive")
    if not ZERO <= scrap_pct < 100:
        raise ValueError("scrap_pct must be in [0, 100)")
    need = qty_per_output / output_quantity * (1 + scrap_pct / Decimal(100))
    return need.quantize(Q6, rounding=ROUND_HALF_UP)


def gross_requirement(quantity: Decimal, qty_per_unit: Decimal) -> Decimal:
    return q4(quantity * qty_per_unit)


def still_needed(gross: Decimal, issued: Decimal) -> Decimal:
    return q4(max(ZERO, gross - issued))


def shortfall_now(needed: Decimal, reserved: Decimal, free: Decimal) -> Decimal:
    return q4(max(ZERO, needed - max(ZERO, reserved) - max(ZERO, free)))


def net_requirement(
    needed: Decimal, reserved: Decimal, free: Decimal, scheduled: Decimal
) -> Decimal:
    return q4(max(ZERO, shortfall_now(needed, reserved, free) - max(ZERO, scheduled)))
