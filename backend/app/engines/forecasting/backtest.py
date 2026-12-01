"""Rolling-origin backtesting and empirical prediction intervals (FR-FCST-04, FR-FCST-06, FCST-04).

Pure engine module:
- Implements at least 4 rolling cutoffs.
- Evaluates candidate models out-of-sample.
- Computes empirical residuals and P10-P90 prediction intervals.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from app.engines.forecasting.baselines import (
    forecast_ma4,
    forecast_ma8,
    forecast_naive,
    forecast_seasonal_naive,
    forecast_ses,
)
from app.engines.forecasting.metrics import calculate_metrics
from app.engines.forecasting.types import (
    ConfidenceTier,
    DemandPoint,
    ForecastMetrics,
    ForecastValueResult,
    ItemAttributes,
    ModelType,
)
from app.engines.forecasting.xgboost_model import (
    GlobalXGBoostModel,
    build_dataset,
)


def select_backtest_cutoffs(
    total_len: int,
    num_origins: int = 4,
    test_horizon: int = 2,
    min_train: int = 8,
) -> list[int]:
    """Calculate `num_origins` cutoff indices for rolling-origin evaluation.

    Cutoffs satisfy: min_train <= c_1 < c_2 < ... < c_k <= total_len - test_horizon.
    """
    max_cutoff = total_len - test_horizon
    if max_cutoff < min_train:
        return []

    available_range = max_cutoff - min_train
    if available_range < num_origins - 1:
        # Step size of 1 point if range is tight
        return [min_train + i for i in range(min(num_origins, available_range + 1))]

    step = max(1, available_range // (num_origins - 1))
    cutoffs = [min_train + i * step for i in range(num_origins - 1)]
    cutoffs.append(max_cutoff)
    return sorted(list(set(cutoffs)))


def compute_prediction_intervals(
    point_forecast: list[float],
    residuals: list[float],
    tier: ConfidenceTier,
    start_date: date,
) -> list[ForecastValueResult]:
    """Compute empirical P10 and P90 intervals from backtest residuals (FR-FCST-06).

    Residual definition: e = actual - predicted.
    If tier is LOW, intervals are widened by 1.5x (FR-FCST-07, FCST-06).
    """
    if residuals and len(residuals) >= 4:
        # P10 and P90 percentiles of empirical residuals
        q10 = float(np.percentile(residuals, 10))
        q90 = float(np.percentile(residuals, 90))
    elif residuals:
        q10 = min(residuals)
        q90 = max(residuals)
    else:
        # Fallback if no residuals: 15% default spread
        q10 = -0.15
        q90 = 0.15

    results: list[ForecastValueResult] = []
    for h, pt in enumerate(point_forecast, start=1):
        pt_val = max(0.0, float(pt))
        target_monday = start_date + timedelta(days=7 * (h - 1))

        if residuals and len(residuals) >= 4:
            # Shift point forecast by residual quantiles
            p10 = max(0.0, pt_val + q10)
            p90 = max(pt_val, pt_val + q90)
        else:
            p10 = max(0.0, pt_val * (1.0 + q10))
            p90 = max(pt_val, pt_val * (1.0 + q90))

        # Ensure valid ordering: 0 <= p10 <= pt <= p90
        p10 = min(p10, pt_val)
        p90 = max(p90, pt_val)

        if tier == ConfidenceTier.LOW:
            # FCST-06: 12 weeks -> LOW with widened interval
            spread = max(1.0, (p90 - p10) * 1.5)
            p10 = max(0.0, pt_val - (spread / 2.0))
            p90 = pt_val + (spread / 2.0)

        results.append(
            ForecastValueResult(
                period_start=target_monday,
                horizon_step=h,
                point=round(pt_val, 4),
                p10=round(p10, 4),
                p90=round(p90, 4),
            )
        )
    return results


def run_model_backtest(
    model_type: str,
    history: list[DemandPoint],
    item_attr: ItemAttributes,
    cutoffs: list[int],
    test_horizon: int,
    global_xgb: GlobalXGBoostModel | None = None,
) -> tuple[ForecastMetrics, list[float]]:
    """Execute rolling-origin backtest for a specific model over given cutoffs.

    Returns (out_of_sample_metrics, residuals).
    """
    all_actuals: list[float] = []
    all_predictions: list[float] = []
    residuals: list[float] = []

    for c in cutoffs:
        train_pts = history[:c]
        train_vals = [float(p.quantity) for p in train_pts]
        test_pts = history[c : c + test_horizon]
        test_vals = [float(p.quantity) for p in test_pts]
        actual_h = len(test_vals)

        if model_type == ModelType.NAIVE:
            preds = forecast_naive(train_vals, actual_h)
        elif model_type == ModelType.MOVING_AVERAGE_4:
            if len(train_vals) < 4:
                preds = forecast_naive(train_vals, actual_h)
            else:
                preds = forecast_ma4(train_vals, actual_h)
        elif model_type == ModelType.MOVING_AVERAGE_8:
            if len(train_vals) < 8:
                preds = forecast_naive(train_vals, actual_h)
            else:
                preds = forecast_ma8(train_vals, actual_h)
        elif model_type == ModelType.SEASONAL_NAIVE:
            if len(train_vals) < 104:
                continue
            preds = forecast_seasonal_naive(train_vals, actual_h)
        elif model_type == ModelType.SES:
            preds, _ = forecast_ses(train_vals, actual_h)
        elif model_type == ModelType.XGBOOST:
            # Train a local cutoff XGBoost model to ensure zero future leakage
            ds = build_dataset([(item_attr, train_pts)])
            if len(ds) >= 8:
                local_xgb = GlobalXGBoostModel.fit(ds, params={"n_estimators": 40, "max_depth": 3})
                preds = local_xgb.forecast_recursive(train_pts, item_attr, actual_h)
            else:
                preds = forecast_naive(train_vals, actual_h)
        else:
            preds = forecast_naive(train_vals, actual_h)

        for a, p in zip(test_vals, preds, strict=True):
            all_actuals.append(a)
            all_predictions.append(p)
            residuals.append(a - p)

    if not all_actuals:
        # Fallback if no evaluation could be run
        return ForecastMetrics(mae=0.0, rmse=0.0, wape=1.0, mase=1.0, bias=0.0, mape=None), []

    initial_train_vals = [float(p.quantity) for p in history[: cutoffs[0]]]
    metrics = calculate_metrics(
        actuals=all_actuals,
        predictions=all_predictions,
        in_sample_history=initial_train_vals,
    )
    return metrics, residuals
