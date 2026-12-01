"""Pure baseline demand forecasting models (FR-FCST-02, FCST-02).

All models operate on a pure list/array of historical values and return a list of
forecasted floats for the requested horizon.
No side effects, no mutation of inputs.
"""

from __future__ import annotations


def forecast_naive(history: list[float], horizon: int) -> list[float]:
    """Naive model: forecast is equal to the last observed period's demand."""
    if not history:
        raise ValueError("History cannot be empty for naive forecast")
    if horizon <= 0:
        return []
    last_val = max(0.0, float(history[-1]))
    return [last_val] * horizon


def forecast_ma4(history: list[float], horizon: int) -> list[float]:
    """Moving average (4 weeks): forecast is the mean of the last 4 weeks.

    Requires at least 4 historical points.
    """
    if len(history) < 4:
        raise ValueError("Moving average (4 weeks) requires at least 4 historical points")
    if horizon <= 0:
        return []
    avg = max(0.0, float(sum(history[-4:]) / 4.0))
    return [avg] * horizon


def forecast_ma8(history: list[float], horizon: int) -> list[float]:
    """Moving average (8 weeks): forecast is the mean of the last 8 weeks.

    Requires at least 8 historical points.
    """
    if len(history) < 8:
        raise ValueError("Moving average (8 weeks) requires at least 8 historical points")
    if horizon <= 0:
        return []
    avg = max(0.0, float(sum(history[-8:]) / 8.0))
    return [avg] * horizon


def forecast_seasonal_naive(
    history: list[float], horizon: int, season_len: int = 52
) -> list[float]:
    """Seasonal naive model: forecast is equal to the demand from the same season last year.

    FR-FCST-02: Only eligible when history has at least 104 weeks (2 full seasonal cycles).
    """
    if len(history) < 2 * season_len:
        raise ValueError(
            f"Seasonal naive requires at least {2 * season_len} points (2 full seasonal cycles), "
            f"got {len(history)}"
        )
    if horizon <= 0:
        return []

    result: list[float] = []
    for h in range(1, horizon + 1):
        # Look back 52 weeks from the horizon target
        # For h=1..52, that is history[-season_len + (h - 1)]
        offset = (h - 1) % season_len
        idx = len(history) - season_len + offset
        val = max(0.0, float(history[idx]))
        result.append(val)
    return result


def forecast_ses(
    history: list[float], horizon: int, alpha: float | None = None
) -> tuple[list[float], float]:
    """Simple Exponential Smoothing (SES).

    Level: l_0 = y_0
           l_t = alpha * y_t + (1 - alpha) * l_{t-1}
    Forecast: y_{T+h} = l_{T-1} for all h >= 1.

    If alpha is None, grid-searches alpha in [0.05, 0.7] minimizing 1-step SSE.
    Returns (forecast_values, fitted_alpha).
    """
    if not history:
        raise ValueError("History cannot be empty for SES forecast")
    if len(history) == 1:
        val = max(0.0, float(history[0]))
        return [val] * horizon, 0.2

    if alpha is None:
        best_alpha = 0.2
        best_sse = float("inf")
        candidates = [0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7]
        for a in candidates:
            sse = 0.0
            level = float(history[0])
            for t in range(1, len(history)):
                pred = level
                actual = float(history[t])
                sse += (actual - pred) ** 2
                level = a * actual + (1.0 - a) * level
            if sse < best_sse:
                best_sse = sse
                best_alpha = a
        alpha = best_alpha

    # Compute final level with selected alpha
    level = float(history[0])
    for t in range(1, len(history)):
        level = alpha * float(history[t]) + (1.0 - alpha) * level

    final_forecast = max(0.0, float(level))
    return [final_forecast] * horizon, alpha
