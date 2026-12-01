"""Pure demand forecasting engine (Module C)."""

from app.engines.forecasting.backtest import (
    compute_prediction_intervals,
    run_model_backtest,
    select_backtest_cutoffs,
)
from app.engines.forecasting.baselines import (
    forecast_ma4,
    forecast_ma8,
    forecast_naive,
    forecast_seasonal_naive,
    forecast_ses,
)
from app.engines.forecasting.history_builder import (
    OutflowRecord,
    build_weekly_history_from_outflows,
    is_demand_outflow,
    monday_of,
)
from app.engines.forecasting.metrics import calculate_metrics
from app.engines.forecasting.selection import select_best_model_for_item
from app.engines.forecasting.types import (
    ConfidenceTier,
    DemandPoint,
    ForecastMetrics,
    ForecastValueResult,
    ItemAttributes,
    ItemForecastResult,
    ModelEvaluation,
    ModelType,
)
from app.engines.forecasting.xgboost_model import (
    FEATURE_NAMES,
    FeatureRow,
    GlobalXGBoostModel,
    assert_no_lookahead_leakage,
    build_dataset,
    build_features_for_index,
)

__all__ = [
    "ConfidenceTier",
    "DemandPoint",
    "FEATURE_NAMES",
    "FeatureRow",
    "ForecastMetrics",
    "ForecastValueResult",
    "GlobalXGBoostModel",
    "ItemAttributes",
    "ItemForecastResult",
    "ModelEvaluation",
    "ModelType",
    "OutflowRecord",
    "assert_no_lookahead_leakage",
    "build_dataset",
    "build_features_for_index",
    "build_weekly_history_from_outflows",
    "calculate_metrics",
    "compute_prediction_intervals",
    "forecast_ma4",
    "forecast_ma8",
    "forecast_naive",
    "forecast_seasonal_naive",
    "forecast_ses",
    "is_demand_outflow",
    "monday_of",
    "run_model_backtest",
    "select_backtest_cutoffs",
    "select_best_model_for_item",
]
