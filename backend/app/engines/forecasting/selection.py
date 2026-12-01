"""Model selection and confidence tier assignment (FR-FCST-05, FR-FCST-07, FCST-05, FCST-06).

Pure engine module:
- Compares candidates by rolling-origin backtest WAPE.
- Honest selection: XGBoost must beat best baseline by >= 5% relative WAPE,
  or the best baseline wins.
- Assigns confidence tiers:
  * INSUFFICIENT: < 8 weeks of history (no statistical forecast shown)
  * LOW: 8-25 weeks (moving-average fallback with widened interval)
  * MEDIUM: >= 26 weeks
  * HIGH: >= 52 weeks and WAPE <= 20%
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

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
from app.engines.forecasting.types import (
    ConfidenceTier,
    DemandPoint,
    ItemAttributes,
    ItemForecastResult,
    ModelEvaluation,
    ModelType,
)
from app.engines.forecasting.xgboost_model import (
    FEATURE_NAMES,
    GlobalXGBoostModel,
)


def select_best_model_for_item(
    item_attr: ItemAttributes,
    history: list[DemandPoint],
    horizon: int = 12,
    global_xgb: GlobalXGBoostModel | None = None,
) -> ItemForecastResult:
    """Run rolling-origin backtests, evaluate baselines and ML, and assign confidence tier.

    FCST-05 & FCST-06 rules:
    - History < 8 weeks: INSUFFICIENT (no forecast).
    - 8 <= History < 26 weeks: LOW (moving-average fallback, widened intervals).
    - History >= 26 weeks: MEDIUM (or HIGH if >= 52 weeks and WAPE <= 0.20).
    - XGBoost must beat best baseline by >= 5% relative WAPE:
      (best_baseline_wape - xgb_wape) / best_baseline_wape >= 0.05.
    """
    history_count = len(history)
    history_vals = [float(p.quantity) for p in history]
    first_forecast_date = history[-1].period_start + timedelta(days=7) if history else date.today()

    # FCST-06: < 8 weeks -> INSUFFICIENT, no forecast shown
    if history_count < 8:
        return ItemForecastResult(
            item_id=item_attr.item_id,
            sku=item_attr.sku,
            confidence_tier=ConfidenceTier.INSUFFICIENT,
            selected_model=None,
            all_models=[],
            history_count=history_count,
            error=f"Insufficient historical data ({history_count} weeks < 8 minimum)",
        )

    # Determine confidence tier floor
    if history_count < 26:
        tier_floor = ConfidenceTier.LOW
    elif history_count < 52:
        tier_floor = ConfidenceTier.MEDIUM
    else:
        tier_floor = ConfidenceTier.HIGH  # pending WAPE check

    # Set up rolling-origin backtest cutoffs (at least 4 origins, min train = 8)
    # For short history (e.g. 8-12 weeks), cutoffs can be 1-step tests
    test_step = 2 if history_count >= 16 else 1
    cutoffs = select_backtest_cutoffs(
        total_len=history_count,
        num_origins=4,
        test_horizon=test_step,
        min_train=max(4, min(8, history_count - 4)),
    )
    if not cutoffs:
        cutoffs = [history_count - 1]

    # Evaluate candidate baseline models
    candidate_types = [
        ModelType.NAIVE,
        ModelType.MOVING_AVERAGE_4,
        ModelType.MOVING_AVERAGE_8,
        ModelType.SES,
    ]
    if history_count >= 104:
        candidate_types.append(ModelType.SEASONAL_NAIVE)

    # For 8-25 weeks, XGBoost is not trained; only evaluated if history >= 26
    can_run_xgb = history_count >= 26 and global_xgb is not None

    evaluations: list[ModelEvaluation] = []

    # 1. Backtest baselines
    for mtype in candidate_types:
        metrics, residuals = run_model_backtest(
            model_type=mtype,
            history=history,
            item_attr=item_attr,
            cutoffs=cutoffs,
            test_horizon=test_step,
        )

        # Generate full forward point forecast
        if mtype == ModelType.NAIVE:
            pts = forecast_naive(history_vals, horizon)
            params: dict[str, Any] = {}
        elif mtype == ModelType.MOVING_AVERAGE_4:
            pts = forecast_ma4(history_vals, horizon)
            params = {"window": 4}
        elif mtype == ModelType.MOVING_AVERAGE_8:
            pts = forecast_ma8(history_vals, horizon)
            params = {"window": 8}
        elif mtype == ModelType.SEASONAL_NAIVE:
            pts = forecast_seasonal_naive(history_vals, horizon)
            params = {"season_len": 52}
        elif mtype == ModelType.SES:
            pts, fit_alpha = forecast_ses(history_vals, horizon)
            params = {"alpha": round(fit_alpha, 4)}
        else:
            pts = forecast_naive(history_vals, horizon)
            params = {}

        values = compute_prediction_intervals(
            point_forecast=pts,
            residuals=residuals,
            tier=tier_floor,
            start_date=first_forecast_date,
        )

        evaluations.append(
            ModelEvaluation(
                model_type=mtype,
                params=params,
                features=[],
                train_start=history[0].period_start,
                train_end=history[-1].period_start,
                n_points=history_count,
                metrics=metrics,
                baseline_wape=None,
                confidence_tier=tier_floor,
                selected=False,
                selection_reason=None,
                values=values,
                residuals=residuals,
            )
        )

    # Find best baseline by lowest WAPE
    best_baseline = min(evaluations, key=lambda m: m.metrics.wape)
    best_base_wape = best_baseline.metrics.wape

    # 2. Backtest XGBoost if eligible
    xgb_eval: ModelEvaluation | None = None
    if can_run_xgb and global_xgb is not None:
        xgb_metrics, xgb_residuals = run_model_backtest(
            model_type=ModelType.XGBOOST,
            history=history,
            item_attr=item_attr,
            cutoffs=cutoffs,
            test_horizon=test_step,
            global_xgb=global_xgb,
        )
        xgb_pts = global_xgb.forecast_recursive(history, item_attr, horizon)
        xgb_values = compute_prediction_intervals(
            point_forecast=xgb_pts,
            residuals=xgb_residuals,
            tier=tier_floor,
            start_date=first_forecast_date,
        )

        xgb_eval = ModelEvaluation(
            model_type=ModelType.XGBOOST,
            params=global_xgb.params,
            features=FEATURE_NAMES,
            train_start=history[0].period_start,
            train_end=history[-1].period_start,
            n_points=history_count,
            metrics=xgb_metrics,
            baseline_wape=best_base_wape,
            confidence_tier=tier_floor,
            selected=False,
            selection_reason=None,
            values=xgb_values,
            residuals=xgb_residuals,
        )
        evaluations.append(xgb_eval)

    # 3. Model selection rule (FR-FCST-05, FCST-05)
    selected_model: ModelEvaluation
    if xgb_eval is not None:
        xgb_wape = xgb_eval.metrics.wape
        if best_base_wape > 0.0:
            rel_improvement = (best_base_wape - xgb_wape) / best_base_wape
        else:
            rel_improvement = 0.0

        if rel_improvement >= 0.05:
            # XGBoost beat baseline by at least 5% relative WAPE
            xgb_eval.selected = True
            xgb_eval.selection_reason = (
                f"XGBoost beat best baseline ({best_baseline.model_type}) by {rel_improvement:.1%} "
                f"relative WAPE (WAPE: {xgb_wape:.4f} vs {best_base_wape:.4f})"
            )
            selected_model = xgb_eval
        else:
            # Baseline wins!
            best_baseline.selected = True
            diff_msg = (
                f"{rel_improvement:.1%}" if rel_improvement >= 0 else f"{rel_improvement:.1%}"
            )
            best_baseline.selection_reason = (
                f"{best_baseline.model_type} selected: XGBoost did not beat baseline by >= 5% "
                f"relative WAPE (relative margin: {diff_msg}, threshold: 5.0%)"
            )
            selected_model = best_baseline
    else:
        # LOW confidence or no XGBoost -> best baseline selected
        best_baseline.selected = True
        if tier_floor == ConfidenceTier.LOW:
            best_baseline.selection_reason = (
                f"{best_baseline.model_type} selected: LOW confidence tier "
                f"({history_count} weeks < 26), using moving-average fallback "
                "with widened intervals"
            )
        else:
            best_baseline.selection_reason = (
                f"{best_baseline.model_type} selected as best baseline by backtest WAPE"
            )
        selected_model = best_baseline

    # 4. Final confidence tier check (FR-FCST-07)
    # HIGH requires: >= 52 weeks AND WAPE <= 20%
    final_tier: ConfidenceTier
    if history_count >= 52:
        if selected_model.metrics.wape <= 0.20:
            final_tier = ConfidenceTier.HIGH
        else:
            final_tier = ConfidenceTier.MEDIUM
    elif history_count >= 26:
        final_tier = ConfidenceTier.MEDIUM
    else:
        final_tier = ConfidenceTier.LOW

    # Update confidence tier on evaluation objects
    for ev in evaluations:
        ev.confidence_tier = final_tier

    return ItemForecastResult(
        item_id=item_attr.item_id,
        sku=item_attr.sku,
        confidence_tier=final_tier,
        selected_model=selected_model,
        all_models=evaluations,
        history_count=history_count,
        error=None,
    )
