"""Pure forecasting engine: types and data structures.

Pure by construction: immutable inputs, result objects, no database, no network,
no clock access (ADR-03).
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any


class ModelType(enum.StrEnum):
    NAIVE = "naive"
    MOVING_AVERAGE_4 = "moving_average_4"
    MOVING_AVERAGE_8 = "moving_average_8"
    SEASONAL_NAIVE = "seasonal_naive"
    SES = "ses"
    XGBOOST = "xgboost"


class ConfidenceTier(enum.StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INSUFFICIENT = "INSUFFICIENT"


@dataclass(frozen=True)
class DemandPoint:
    period_start: date
    quantity: float
    censored: bool = False


@dataclass(frozen=True)
class ItemAttributes:
    item_id: uuid.UUID
    sku: str
    name: str
    category_id: uuid.UUID | None = None
    standard_cost: float = 0.0
    item_type: str = "raw_material"


@dataclass(frozen=True)
class ForecastMetrics:
    mae: float
    rmse: float
    wape: float
    mase: float
    bias: float
    mape: float | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "mae": round(self.mae, 4),
            "rmse": round(self.rmse, 4),
            "wape": round(self.wape, 6),
            "mase": round(self.mase, 4),
            "bias": round(self.bias, 4),
        }
        if self.mape is not None:
            d["mape"] = round(self.mape, 6)
        else:
            d["mape"] = None
        return d


@dataclass(frozen=True)
class ForecastValueResult:
    period_start: date
    horizon_step: int
    point: float
    p10: float
    p90: float


@dataclass
class ModelEvaluation:
    model_type: str
    params: dict[str, Any]
    features: list[str]
    train_start: date
    train_end: date
    n_points: int
    metrics: ForecastMetrics
    baseline_wape: float | None
    confidence_tier: ConfidenceTier
    selected: bool
    selection_reason: str | None
    values: list[ForecastValueResult] = field(default_factory=list)
    residuals: list[float] = field(default_factory=list)


@dataclass
class ItemForecastResult:
    item_id: uuid.UUID
    sku: str
    confidence_tier: ConfidenceTier
    selected_model: ModelEvaluation | None
    all_models: list[ModelEvaluation] = field(default_factory=list)
    history_count: int = 0
    error: str | None = None
