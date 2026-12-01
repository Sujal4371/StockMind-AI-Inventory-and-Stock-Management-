"""Planning view and Net Requirement (Projected Available Balance) calculations (Phase 1 §9.6)."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from app.engines.twin.types import NetRequirement, NetRequirementSchedulePoint

if TYPE_CHECKING:
    pass


def calculate_net_requirement(
    opening_stock: float,
    safety_stock: float,
    dates: list[date],
    daily_receipts: list[float],
    daily_gross_requirements: list[float],
) -> tuple[list[float], NetRequirement]:
    """Calculate time-phased Projected Available Balance (PAB) and Net Requirement.

    Formula (§9.6):
    PAB_i(d) = S_i(0) + sum_{k<=d} R_i(k) - sum_{k<=d} G_i(k)
    NR_i(d)  = max(0, max_{k<=d} -PAB_i(k))
    NR_i^{SS}(d) = max(0, max_{k<=d} (SS_i - PAB_i(k)))
    """
    pab_series: list[float] = []
    nr_series: list[float] = []
    nr_ss_series: list[float] = []

    cum_receipts = 0.0
    cum_gross = 0.0
    max_deficit = 0.0
    max_ss_deficit = 0.0

    schedule: list[NetRequirementSchedulePoint] = []
    first_needed_date: date | None = None
    prev_nr = 0.0

    for idx, d in enumerate(dates):
        cum_receipts += daily_receipts[idx]
        cum_gross += daily_gross_requirements[idx]

        pab = opening_stock + cum_receipts - cum_gross
        pab_series.append(round(pab, 4))

        if pab < -1e-6 and first_needed_date is None:
            first_needed_date = d

        deficit = max(0.0, -pab)
        if deficit > max_deficit:
            max_deficit = deficit
        nr_series.append(round(max_deficit, 4))

        ss_deficit = max(0.0, safety_stock - pab)
        if ss_deficit > max_ss_deficit:
            max_ss_deficit = ss_deficit
        nr_ss_series.append(round(max_ss_deficit, 4))

        # Record schedule point whenever net requirement increases
        curr_nr = round(max_deficit, 4)
        if curr_nr > prev_nr + 1e-6:
            schedule.append(
                NetRequirementSchedulePoint(
                    date=d,
                    cumulative_qty=curr_nr,
                )
            )
            prev_nr = curr_nr

    net_req = NetRequirement(
        quantity=round(max_deficit, 4),
        first_needed_date=first_needed_date,
        schedule=schedule,
        quantity_incl_safety_stock=round(max_ss_deficit, 4),
    )

    return pab_series, net_req
