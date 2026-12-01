"""Pydantic schemas for Demand Forecasting (Phase 4, Module C)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DemandPointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    period_start: date
    quantity: Decimal
    censored: bool
    source: str


class DemandHistoryResponse(BaseModel):
    item_id: uuid.UUID
    sku: str | None = None
    item_name: str | None = None
    points: list[DemandPointOut]


class ForecastRunCreate(BaseModel):
    item_ids: list[uuid.UUID] | None = None
    horizon_weeks: int = Field(12, ge=1, le=26)
    rebuild_history: bool = False


class ForecastRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    horizon_weeks: int
    code_version: str
    job_id: uuid.UUID | None = None
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class ModelMetricsOut(BaseModel):
    mae: float
    rmse: float
    wape: float
    mase: float
    bias: float
    mape: float | None = None


class ForecastValueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    period_start: date
    horizon_step: int
    point: Decimal
    p10: Decimal
    p90: Decimal


class ForecastModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    item_id: uuid.UUID
    model_type: str
    params: dict[str, Any]
    features: list[str]
    train_start: date
    train_end: date
    n_points: int
    metrics: dict[str, Any]
    baseline_wape: Decimal | None = None
    confidence_tier: str
    selected: bool
    selection_reason: str | None = None
    is_active: bool
    created_at: datetime
    values: list[ForecastValueOut] = Field(default_factory=list)


class ForecastRunDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run: ForecastRunOut
    models: list[ForecastModelOut]


class ActiveForecastOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: uuid.UUID
    sku: str
    item_name: str
    model_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    model_type: str | None = None
    confidence_tier: str
    metrics: dict[str, Any] | None = None
    selection_reason: str | None = None
    is_active: bool
    history_count: int
    values: list[ForecastValueOut] = Field(default_factory=list)


class ModelActivateRequest(BaseModel):
    model_id: uuid.UUID


class RebuildHistoryResponse(BaseModel):
    items_processed: int
    weeks_created: int
