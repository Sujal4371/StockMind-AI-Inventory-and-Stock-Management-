"""Pydantic V2 schemas for Digital Twin REST API (Phase 1 §8.8)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ScenarioModificationIn(BaseModel):
    type: str
    supplier_id: str | None = None
    delay_days: int | None = None
    po_ids: list[str] | None = None
    applies_to_new_orders: bool = True
    pct: float | None = None
    scope: str | None = None
    item_ids: list[str] | None = None
    category_ids: list[str] | None = None
    from_day: int | None = None
    to_day: int | None = None
    open_po_handling: str | None = None
    applies_to: str | None = None
    all: bool = False
    production_line_id: str | None = None
    item_id: str | None = None
    quantity: float | None = None
    start_day: int | None = None
    end_day: int | None = None
    priority: int = 1
    po_id: str | None = None
    from_supplier_id: str | None = None
    to_supplier_id: str | None = None
    order_day: int = 1
    amount: float | None = None
    include_committed: bool = False
    order_id: str | None = None
    new_start_day: int | None = None
    new_end_day: int | None = None
    new_priority: int | None = None
    new_line_id: str | None = None


class ScenarioOptionsIn(BaseModel):
    demand_source: str = "orders_plus_forecast"
    firm_fence_days: int = 14
    replenishment_policy: str = "none"
    include_unapproved_pos: bool = False
    overdue_po_rule: dict[str, Any] = Field(
        default_factory=lambda: {"mode": "arrive_on_day", "day": 1}
    )
    expedite_premium_pct: float | None = None
    delay_penalty_per_order_day: float | None = None
    item_scope: dict[str, list[str]] | None = None


class ScenarioIn(BaseModel):
    name: str = "Scenario"
    description: str | None = None
    horizon_days: int = 30
    options: ScenarioOptionsIn = Field(default_factory=ScenarioOptionsIn)
    modifications: list[ScenarioModificationIn] = Field(default_factory=list)


class SimulationRunRequest(BaseModel):
    snapshot_id: uuid.UUID | None = None
    scenario_id: uuid.UUID | None = None
    scenario: ScenarioIn | None = None
    mode: str = "deterministic"
    save_scenario: bool = False


class DailySeriesResponse(BaseModel):
    item_id: str
    sku: str
    dates: list[str]
    opening: list[float]
    receipts: list[float]
    requested: list[float]
    fulfilled: list[float]
    gap: list[float]
    closing: list[float]
    safety_stock: list[float]
    pab: list[float]


class SnapshotSummaryResponse(BaseModel):
    id: uuid.UUID
    as_of: datetime
    content_hash: str
    item_count: int
    order_count: int
    created_at: datetime


class ScenarioResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    horizon_days: int
    options: dict[str, Any]
    modifications: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class SimulationRunSummaryResponse(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    mode: str
    created_at: datetime
    completed_at: datetime | None
    summary: dict[str, Any]


class ApplyMitigationResponse(BaseModel):
    scenario: ScenarioIn
