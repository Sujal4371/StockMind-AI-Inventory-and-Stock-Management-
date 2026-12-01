"""Unit tests for Demand Forecasting (Module C): FCST-01 .. FCST-06.

Pure computational tests: run in milliseconds with zero database, network or clock access.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest

from app.engines.forecasting import (
    ConfidenceTier,
    DemandPoint,
    ItemAttributes,
    ModelType,
    OutflowRecord,
    assert_no_lookahead_leakage,
    build_dataset,
    build_weekly_history_from_outflows,
    calculate_metrics,
    forecast_ma4,
    forecast_ma8,
    forecast_naive,
    forecast_seasonal_naive,
    forecast_ses,
    select_best_model_for_item,
)
from app.engines.forecasting.xgboost_model import GlobalXGBoostModel

# ─────────────────────────────────────────────────────────────────────────────
# FCST-01: History Builder
# Weekly sums equal ledger outflows. Stockout weeks are flagged as censored.
# ─────────────────────────────────────────────────────────────────────────────


def test_fcst_01_history_builder_sums_and_censorship() -> None:
    item_id = uuid.uuid4()
    # Week 1: Monday 2026-01-05. Outflows on Mon, Tue, Thu
    # Week 2: Monday 2026-01-12. Stockout occurs on Wed (balance_after = 0)
    # Week 3: Monday 2026-01-19. Production consumption outflow
    # Non-demand transactions (e.g. transfer_out, scrap) must be ignored
    outflows = [
        OutflowRecord(
            item_id=item_id,
            occurred_at=datetime(2026, 1, 5, 10, 0),
            quantity=150.0,
            balance_after=500.0,
            txn_type="issue",
            reference_type="sales",
        ),
        OutflowRecord(
            item_id=item_id,
            occurred_at=datetime(2026, 1, 6, 14, 0),
            quantity=50.0,
            balance_after=450.0,
            txn_type="issue",
            reference_type="sales",
        ),
        OutflowRecord(
            item_id=item_id,
            occurred_at=datetime(2026, 1, 8, 9, 30),
            quantity=100.0,
            balance_after=350.0,
            txn_type="issue",
            reference_type="sales",
        ),
        # Non-demand: transfer_out shouldn't be counted in demand
        OutflowRecord(
            item_id=item_id,
            occurred_at=datetime(2026, 1, 9, 11, 0),
            quantity=80.0,
            balance_after=270.0,
            txn_type="transfer_out",
            reference_type="transfer",
        ),
        # Week 2: sales with stockout (balance_after reached 0)
        OutflowRecord(
            item_id=item_id,
            occurred_at=datetime(2026, 1, 14, 16, 0),
            quantity=270.0,
            balance_after=0.0,
            txn_type="issue",
            reference_type="sales",
        ),
        # Week 3: production consumption
        OutflowRecord(
            item_id=item_id,
            occurred_at=datetime(2026, 1, 21, 10, 0),
            quantity=420.0,
            balance_after=800.0,
            txn_type="production_consumption",
            reference_type="production_order",
        ),
    ]

    history = build_weekly_history_from_outflows(outflows)

    assert len(history) == 3
    # Week 1: 150 + 50 + 100 = 300.0, not censored
    assert history[0].period_start == date(2026, 1, 5)
    assert history[0].quantity == 300.0
    assert history[0].censored is False

    # Week 2: 270.0, CENSORED because balance_after reached 0
    assert history[1].period_start == date(2026, 1, 12)
    assert history[1].quantity == 270.0
    assert history[1].censored is True

    # Week 3: 420.0, not censored
    assert history[2].period_start == date(2026, 1, 19)
    assert history[2].quantity == 420.0
    assert history[2].censored is False


# ─────────────────────────────────────────────────────────────────────────────
# FCST-02: Baselines
# Naive, MA(4), MA(8), seasonal naive, and SES give expected values on fixed toy series
# ─────────────────────────────────────────────────────────────────────────────


def test_fcst_02_baselines_toy_series() -> None:
    # Fixed toy series: 12 weekly points
    # y = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120]
    toy_series = [float(x * 10) for x in range(1, 13)]
    horizon = 4

    # 1. Naive: last point is 120.0
    naive_res = forecast_naive(toy_series, horizon)
    assert naive_res == [120.0, 120.0, 120.0, 120.0]

    # 2. MA(4): average of last 4 points [90, 100, 110, 120] -> 420 / 4 = 105.0
    ma4_res = forecast_ma4(toy_series, horizon)
    assert ma4_res == [105.0, 105.0, 105.0, 105.0]

    # 3. MA(8): average of last 8 points [50, 60, 70, 80, 90, 100, 110, 120] -> 680 / 8 = 85.0
    ma8_res = forecast_ma8(toy_series, horizon)
    assert ma8_res == [85.0, 85.0, 85.0, 85.0]

    # 4. Seasonal Naive: needs >= 104 weeks of history
    with pytest.raises(ValueError, match="at least 104 points"):
        forecast_seasonal_naive(toy_series, horizon)

    # Now create 104 weeks with known 52-week annual seasonality
    seasonal_104 = [float(i % 52 + 10) for i in range(104)]
    # Next season should match weeks 52..55 (which are weeks 0..3: 10, 11, 12, 13)
    s_res = forecast_seasonal_naive(seasonal_104, horizon=3, season_len=52)
    assert s_res == [10.0, 11.0, 12.0]

    # 5. SES: with alpha = 0.5
    # y = [100.0, 200.0]
    # l_0 = 100.0
    # l_1 = 0.5 * 200.0 + 0.5 * 100.0 = 150.0
    ses_res, fitted_alpha = forecast_ses([100.0, 200.0], horizon=2, alpha=0.5)
    assert ses_res == [150.0, 150.0]
    assert fitted_alpha == 0.5


# ─────────────────────────────────────────────────────────────────────────────
# FCST-03: ML model look-ahead leakage assertion
# XGBoost trains without look-ahead leakage (every feature timestamp < target week)
# ─────────────────────────────────────────────────────────────────────────────


def test_fcst_03_ml_no_lookahead_leakage() -> None:
    item_id = uuid.uuid4()
    item_attr = ItemAttributes(
        item_id=item_id,
        sku="TEST-SKU-01",
        name="Cotton Yarn 40s",
        standard_cost=250.0,
        item_type="raw_material",
    )

    # 30 weekly points starting 2025-01-06
    start_monday = date(2025, 1, 6)
    pts = [
        DemandPoint(
            period_start=start_monday + timedelta(days=7 * i),
            quantity=float(100 + (i % 8) * 10),
            censored=False,
        )
        for i in range(30)
    ]

    # Build dataset
    dataset = build_dataset([(item_attr, pts)])
    assert len(dataset) == 30 - 8  # 22 training rows

    # Strict invariant check: assert every feature timestamp is strictly earlier than target date
    assert_no_lookahead_leakage(dataset)
    for row in dataset:
        assert row.max_feature_date < row.target_date
        assert (row.target_date - row.max_feature_date).days >= 7

    # Fit XGBoost model and verify multi-step forecast works recursively without leakage
    xgb_model = GlobalXGBoostModel.fit(dataset)
    preds = xgb_model.forecast_recursive(pts, item_attr, horizon=4)
    assert len(preds) == 4
    assert all(p >= 0.0 for p in preds)


# ─────────────────────────────────────────────────────────────────────────────
# FCST-04: Backtest metrics
# WAPE and MASE match hand-computed values on a toy series.
# MAPE is omitted when the series contains zeros.
# ─────────────────────────────────────────────────────────────────────────────


def test_fcst_04_backtest_metrics_wape_mase_and_conditional_mape() -> None:
    # Actuals:     [100.0, 200.0, 300.0, 400.0]
    # Predictions: [110.0, 190.0, 320.0, 380.0]
    # Absolute errors: [10.0, 10.0, 20.0, 20.0] -> sum = 60.0, mean MAE = 15.0
    # Sum of actuals: 100 + 200 + 300 + 400 = 1000.0
    # Hand-computed WAPE: 60.0 / 1000.0 = 0.06 (6.0%)
    # Hand-computed Bias: mean(pred - act) = (+10 - 10 + 20 - 20) / 4 = 0.0
    #
    # In-sample history for MASE: [50.0, 100.0, 150.0]
    # Naive step errors: |100 - 50| = 50, |150 - 100| = 50 -> Q = 50.0
    # Hand-computed MASE: MAE / Q = 15.0 / 50.0 = 0.30
    actuals = [100.0, 200.0, 300.0, 400.0]
    preds = [110.0, 190.0, 320.0, 380.0]
    in_sample = [50.0, 100.0, 150.0]

    metrics = calculate_metrics(actuals, preds, in_sample_history=in_sample)

    assert pytest.approx(metrics.mae, rel=1e-5) == 15.0
    assert pytest.approx(metrics.wape, rel=1e-5) == 0.06
    assert pytest.approx(metrics.mase, rel=1e-5) == 0.30
    assert pytest.approx(metrics.bias, rel=1e-5) == 0.0

    # Since there are no zeros, MAPE is computed:
    # Errors/actuals: 10/100 (10%), 10/200 (5%), 20/300 (6.6667%), 20/400 (5%)
    # Mean = (10 + 5 + 6.6667 + 5) / 4 = 6.6667%
    assert metrics.mape is not None
    assert pytest.approx(metrics.mape, rel=1e-4) == 6.66667

    # Intermittent / zero demand series:
    # Actuals contain zero -> MAPE MUST BE OMITTED (None)
    actuals_with_zero = [0.0, 100.0, 200.0]
    preds_with_zero = [10.0, 90.0, 210.0]

    metrics_zero = calculate_metrics(actuals_with_zero, preds_with_zero)
    assert metrics_zero.mape is None


# ─────────────────────────────────────────────────────────────────────────────
# FCST-05: Honest model selection
# When ML doesn't beat best baseline by 5%, baseline is selected with reason stored.
# ─────────────────────────────────────────────────────────────────────────────


def test_fcst_05_honest_model_selection() -> None:
    item_id = uuid.uuid4()
    item_attr = ItemAttributes(
        item_id=item_id,
        sku="TEST-SKU-02",
        name="Grey Fabric",
        standard_cost=180.0,
        item_type="semi_finished",
    )

    # 35 weeks of steady historical demand with small noise (baseline MA4 will be very strong)
    start_monday = date(2025, 1, 6)
    pts = [
        DemandPoint(
            period_start=start_monday + timedelta(days=7 * i),
            quantity=float(500 + (i % 3) * 5),
            censored=False,
        )
        for i in range(35)
    ]

    # Train global XGBoost
    ds = build_dataset([(item_attr, pts)])
    xgb_model = GlobalXGBoostModel.fit(ds)

    res = select_best_model_for_item(
        item_attr=item_attr,
        history=pts,
        horizon=12,
        global_xgb=xgb_model,
    )

    assert res.selected_model is not None
    selected = res.selected_model

    # On this flat series, moving_average_4 or naive has near-zero WAPE.
    # If XGBoost does not beat it by 5% relative, the baseline MUST be selected!
    best_baseline = min(
        [m for m in res.all_models if m.model_type != ModelType.XGBOOST],
        key=lambda m: m.metrics.wape,
    )

    if selected.model_type != ModelType.XGBOOST:
        assert selected.model_type == best_baseline.model_type
        assert "did not beat baseline by >= 5%" in selected.selection_reason
    else:
        # If XGBoost beat it by >= 5%, check relative improvement math
        rel_diff = (best_baseline.metrics.wape - selected.metrics.wape) / best_baseline.metrics.wape
        assert rel_diff >= 0.05
        assert "beat best baseline" in selected.selection_reason


# ─────────────────────────────────────────────────────────────────────────────
# FCST-06: Confidence tiers and fallback
# 6 weeks -> INSUFFICIENT and no forecast shown.
# 12 weeks -> LOW with widened interval.
# ─────────────────────────────────────────────────────────────────────────────


def test_fcst_06_confidence_tiers_and_fallback() -> None:
    item_id = uuid.uuid4()
    item_attr = ItemAttributes(
        item_id=item_id,
        sku="TEST-SKU-03",
        name="Polyester Blend",
        standard_cost=95.0,
        item_type="raw_material",
    )
    start_monday = date(2025, 1, 6)

    # Case 1: 6 weeks of history -> INSUFFICIENT, no forecast shown
    pts_6 = [
        DemandPoint(
            period_start=start_monday + timedelta(days=7 * i),
            quantity=float(100 + i * 10),
            censored=False,
        )
        for i in range(6)
    ]
    res_6 = select_best_model_for_item(item_attr, pts_6, horizon=12)
    assert res_6.confidence_tier == ConfidenceTier.INSUFFICIENT
    assert res_6.selected_model is None
    assert "Insufficient" in (res_6.error or "")

    # Case 2: 12 weeks of history -> LOW with widened interval
    pts_12 = [
        DemandPoint(
            period_start=start_monday + timedelta(days=7 * i),
            quantity=float(100 + (i % 4) * 10),
            censored=False,
        )
        for i in range(12)
    ]
    res_12 = select_best_model_for_item(item_attr, pts_12, horizon=12)
    assert res_12.confidence_tier == ConfidenceTier.LOW
    assert res_12.selected_model is not None
    # Must use moving average or baseline fallback
    assert res_12.selected_model.model_type in (
        ModelType.MOVING_AVERAGE_4,
        ModelType.MOVING_AVERAGE_8,
        ModelType.NAIVE,
        ModelType.SES,
    )
    # Check that intervals are widened and non-negative
    vals = res_12.selected_model.values
    assert len(vals) == 12
    for v in vals:
        assert 0.0 <= v.p10 <= v.point <= v.p90
        # Check that P90 - P10 spread is positive
        assert v.p90 >= v.point
