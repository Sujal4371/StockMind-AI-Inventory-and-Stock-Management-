"""Forecast evaluation metrics (FR-FCST-04, FCST-04).

Pure functional implementation of MAE, RMSE, WAPE, MASE, Bias, and conditional MAPE.
"""

from __future__ import annotations

import math

from app.engines.forecasting.types import ForecastMetrics


def calculate_metrics(
    actuals: list[float],
    predictions: list[float],
    in_sample_history: list[float] | None = None,
) -> ForecastMetrics:
    """Calculate standard forecast evaluation metrics.

    FCST-04:
    - MAE = mean(|actual - predicted|)
    - RMSE = sqrt(mean((actual - predicted)^2))
    - WAPE = sum(|actual - predicted|) / sum(actual)
    - MASE = MAE / (mean in-sample naive absolute 1-step error)
    - Bias = mean(predicted - actual)  (positive means over-forecasting)
    - MAPE is ONLY reported when no actual in the window is zero.
    """
    if len(actuals) != len(predictions):
        raise ValueError(
            f"Length mismatch: actuals ({len(actuals)}) vs predictions ({len(predictions)})"
        )
    if not actuals:
        raise ValueError("Cannot calculate metrics on empty sequences")

    n = len(actuals)
    abs_errors = [abs(a - p) for a, p in zip(actuals, predictions, strict=True)]
    sq_errors = [(a - p) ** 2 for a, p in zip(actuals, predictions, strict=True)]
    errors = [(p - a) for a, p in zip(actuals, predictions, strict=True)]

    mae = sum(abs_errors) / n
    rmse = math.sqrt(sum(sq_errors) / n)

    sum_actuals = sum(actuals)
    if sum_actuals == 0.0:
        wape = 0.0 if sum(abs_errors) == 0.0 else 1.0
    else:
        wape = sum(abs_errors) / sum_actuals

    # MASE scaling denominator: in-sample 1-step naive error
    # Q = 1/(T-1) * sum_{t=1}^{T-1} |y_t - y_{t-1}|
    scale_series = in_sample_history if in_sample_history is not None else actuals
    if len(scale_series) >= 2:
        naive_errors = [
            abs(scale_series[i] - scale_series[i - 1]) for i in range(1, len(scale_series))
        ]
        q = sum(naive_errors) / len(naive_errors)
    else:
        q = 1.0

    if q > 0.0:
        mase = mae / q
    else:
        mase = 0.0 if mae == 0.0 else mae

    bias = sum(errors) / n

    # Conditional MAPE: only if NO actual is zero
    mape: float | None = None
    if all(a != 0.0 for a in actuals):
        mape = (
            sum(abs(a - p) / abs(a) for a, p in zip(actuals, predictions, strict=True)) / n
        ) * 100.0

    return ForecastMetrics(
        mae=mae,
        rmse=rmse,
        wape=wape,
        mase=mase,
        bias=bias,
        mape=mape,
    )
