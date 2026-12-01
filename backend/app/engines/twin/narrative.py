"""Deterministic templated narrative generator for Digital Twin results (Phase 1 §9.18)."""

from __future__ import annotations

from typing import Any

from app.engines.twin.types import (
    ItemSimulationResult,
    MitigationResult,
    OrderSimulationResult,
)


def generate_narrative(
    horizon_days: int,
    earliest_shortage: dict[str, Any] | None,
    items: list[ItemSimulationResult],
    orders: list[OrderSimulationResult],
    mitigations: list[MitigationResult],
    reference_run_name: str | None = None,
) -> str:
    """Generate deterministic narrative explaining simulation results (§9.18)."""
    parts: list[str] = []

    # 1. Headline
    if earliest_shortage:
        sku = earliest_shortage.get("sku", "Item")
        dt_str = earliest_shortage.get("date", "")
        day_num = earliest_shortage.get("day", 1)
        shortage_items_count = sum(1 for it in items if it.shortage_days > 0)
        parts.append(
            f"Earliest shortage projected on Day {day_num} ({dt_str}) for {sku}. "
            f"A total of {shortage_items_count} item(s) experience projected "
            f"stockouts within {horizon_days} days."
        )
    else:
        parts.append(
            f"No inventory shortages projected across the {horizon_days}-day simulation horizon. "
            "All planned production targets and independent demands are fulfilled."
        )

    # 2. Top impacted orders
    delayed_orders = [o for o in orders if o.delay_days > 0]
    if delayed_orders:
        delayed_orders.sort(key=lambda o: o.delay_days, reverse=True)
        order_summaries = []
        for o in delayed_orders[:3]:
            lb_str = " (lower bound)" if o.delay_is_lower_bound else ""
            factors = [f"{lf.type} ({lf.item_sku or lf.line_name})" for lf in o.limiting_factors]
            f_str = f" constrained by {', '.join(factors)}" if factors else ""
            order_summaries.append(f"{o.number} delayed by {o.delay_days} day(s){lb_str}{f_str}")
        parts.append(f"Production impact: {'; '.join(order_summaries)}.")
    else:
        parts.append("All production orders complete on schedule without delay.")

    # 3. Main mitigation
    if mitigations:
        m1 = mitigations[0]
        parts.append(f"Key recommendation ({m1.rule}): {m1.description}")

    return " ".join(parts)
