"""Demand history builder and censorship detection (FR-FCST-01, FCST-01).

Pure engine module:
- Aggregates ledger outflows (sales issues + production consumption) into weekly Monday buckets.
- Flags weeks with stockouts (balance_after <= 0 or explicit stockout alert) as censored.
- Preserves mathematical identity: weekly sum equals ledger outflows.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.engines.forecasting.types import DemandPoint


@dataclass(frozen=True)
class OutflowRecord:
    item_id: uuid.UUID
    occurred_at: datetime
    quantity: float
    balance_after: float
    txn_type: str
    reference_type: str | None = None


def monday_of(d: date) -> date:
    """Return the Monday of the week containing date `d`."""
    return d - timedelta(days=d.weekday())


def is_demand_outflow(txn_type: str, reference_type: str | None) -> bool:
    """Determine whether a transaction represents operational demand."""
    t = txn_type.lower()
    ref = (reference_type or "").lower()
    # 1. Sales issues: txn_type == 'issue' with reference_type == 'sales'
    if t == "issue" and ref == "sales":
        return True
    # 2. Production consumption: txn_type == 'production_consumption'
    if t == "production_consumption":
        return True
    return False


def build_weekly_history_from_outflows(
    outflows: Iterable[OutflowRecord],
    stockout_dates: Iterable[date] | None = None,
    fill_gap_zeros: bool = True,
    end_date: date | None = None,
) -> list[DemandPoint]:
    """Aggregate raw outflows into weekly Monday DemandPoints.

    FCST-01:
    - Weekly sums equal ledger outflows.
    - Weeks with a recorded stockout (balance_after <= 0 or in stockout_dates)
      are flagged as censored.
    """
    valid_outflows = [r for r in outflows if is_demand_outflow(r.txn_type, r.reference_type)]

    stockout_mondays = {monday_of(d) for d in (stockout_dates or [])}

    # Group outflows by Monday
    weeks_map: dict[date, list[OutflowRecord]] = {}
    for r in valid_outflows:
        d = r.occurred_at.date() if isinstance(r.occurred_at, datetime) else r.occurred_at
        mon = monday_of(d)
        weeks_map.setdefault(mon, []).append(r)

    if not weeks_map and not stockout_mondays:
        return []

    all_mondays = set(weeks_map.keys()) | stockout_mondays
    min_monday = min(all_mondays)
    max_monday = monday_of(end_date) if end_date else max(all_mondays)

    points: list[DemandPoint] = []
    curr = min_monday
    while curr <= max_monday:
        recs = weeks_map.get(curr, [])
        week_qty = sum(r.quantity for r in recs)

        # Flag censored if balance reached 0 or stockout date registered
        is_censored = curr in stockout_mondays or any(r.balance_after <= 0.0 for r in recs)

        if recs or fill_gap_zeros:
            points.append(
                DemandPoint(
                    period_start=curr,
                    quantity=round(week_qty, 4),
                    censored=is_censored,
                )
            )

        curr += timedelta(days=7)

    return sorted(points, key=lambda p: p.period_start)
