"""Global XGBoost forecasting model without look-ahead leakage (FR-FCST-03, FCST-03).

Pure computational module:
- Extracts lag features (1, 2, 4, 8, 52 when available), rolling means and standard deviations,
  week of year, festival season flag, and item attributes.
- Enforces strict no-leakage invariant: every feature timestamp is strictly earlier
  than the target week.
- Supports recursive multi-step forecasting.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np
import xgboost as xgb

from app.engines.forecasting.types import DemandPoint, ItemAttributes

FEATURE_NAMES = [
    "lag_1",
    "lag_2",
    "lag_4",
    "lag_8",
    "lag_52",
    "has_lag_52",
    "rolling_mean_4",
    "rolling_std_4",
    "rolling_mean_8",
    "rolling_std_8",
    "week_of_year",
    "is_festival_season",
    "standard_cost",
    "item_type_code",
    "category_code",
]

ITEM_TYPE_MAP = {
    "raw_material": 1.0,
    "finished_good": 2.0,
    "semi_finished": 3.0,
    "consumable": 4.0,
}


@dataclass(frozen=True)
class FeatureRow:
    target_date: date
    target_value: float
    features: list[float]
    max_feature_date: date
    item_id: uuid.UUID


def build_features_for_index(
    history: list[DemandPoint],
    idx: int,
    item_attr: ItemAttributes,
) -> FeatureRow:
    """Extract features for target at index `idx` (strictly using data from indices < `idx`).

    FCST-03: Asserts max_feature_date < target_date.
    """
    if idx < 8:
        raise ValueError(f"Need at least 8 historical points before target index, got {idx}")

    target_pt = history[idx]
    target_date = target_pt.period_start
    target_value = float(target_pt.quantity)

    # Subsequence strictly before target
    past = history[:idx]
    max_feature_date = past[-1].period_start
    if max_feature_date >= target_date:
        msg = f"Look-ahead leakage: max date {max_feature_date} >= target date {target_date}"
        raise ValueError(msg)

    lag_1 = float(past[-1].quantity)
    lag_2 = float(past[-2].quantity)
    lag_4 = float(past[-4].quantity)
    lag_8 = float(past[-8].quantity)

    if len(past) >= 52:
        lag_52 = float(past[-52].quantity)
        has_lag_52 = 1.0
    else:
        lag_52 = lag_1
        has_lag_52 = 0.0

    # 4-week rolling stats
    last_4_vals = [float(p.quantity) for p in past[-4:]]
    rmean_4 = sum(last_4_vals) / 4.0
    rvar_4 = sum((x - rmean_4) ** 2 for x in last_4_vals) / 4.0
    rstd_4 = math.sqrt(rvar_4)

    # 8-week rolling stats
    last_8_vals = [float(p.quantity) for p in past[-8:]]
    rmean_8 = sum(last_8_vals) / 8.0
    rvar_8 = sum((x - rmean_8) ** 2 for x in last_8_vals) / 8.0
    rstd_8 = math.sqrt(rvar_8)

    # Calendar features for target week
    # ISO week number: 1..53
    week_of_year = float(target_date.isocalendar()[1])
    # Autumn festival season in India (weeks 38-45: Dussehra/Diwali peak demand)
    is_festival = 1.0 if 38 <= week_of_year <= 45 else 0.0

    # Item attributes
    cost = float(item_attr.standard_cost)
    type_code = ITEM_TYPE_MAP.get(item_attr.item_type, 0.0)
    cat_code = (
        float(int(hash(str(item_attr.category_id)) % 1000))
        if item_attr.category_id is not None
        else 0.0
    )

    features = [
        lag_1,
        lag_2,
        lag_4,
        lag_8,
        lag_52,
        has_lag_52,
        rmean_4,
        rstd_4,
        rmean_8,
        rstd_8,
        week_of_year,
        is_festival,
        cost,
        type_code,
        cat_code,
    ]

    return FeatureRow(
        target_date=target_date,
        target_value=target_value,
        features=features,
        max_feature_date=max_feature_date,
        item_id=item_attr.item_id,
    )


def build_dataset(
    items_history: list[tuple[ItemAttributes, list[DemandPoint]]],
) -> list[FeatureRow]:
    """Build global training dataset across all provided items."""
    dataset: list[FeatureRow] = []
    for attr, pts in items_history:
        if len(pts) < 9:
            continue
        for idx in range(8, len(pts)):
            row = build_features_for_index(pts, idx, attr)
            dataset.append(row)
    return dataset


def assert_no_lookahead_leakage(dataset: list[FeatureRow]) -> None:
    """Verify that every feature row strictly uses past data (FCST-03)."""
    for row in dataset:
        assert row.max_feature_date < row.target_date, (
            f"Leakage violation on {row.item_id}: "
            f"feature date {row.max_feature_date} >= target date {row.target_date}"
        )


class GlobalXGBoostModel:
    """Trained XGBoost model wrapper for multi-step recursive forecasting."""

    def __init__(self, booster: xgb.Booster, params: dict[str, Any]):
        self.booster = booster
        self.params = params

    @classmethod
    def fit(
        cls,
        dataset: list[FeatureRow],
        params: dict[str, Any] | None = None,
    ) -> GlobalXGBoostModel:
        """Fit global XGBoost regressor on extracted feature rows."""
        assert_no_lookahead_leakage(dataset)
        if not dataset:
            raise ValueError("Cannot train XGBoost on empty dataset")

        n_rounds = 60
        train_params: dict[str, Any] = {
            "max_depth": 3,
            "eta": 0.08,
            "seed": 42,
            "objective": "reg:squarederror",
            "nthread": 1,
            "verbosity": 0,
        }
        if params:
            if "n_estimators" in params:
                n_rounds = int(params["n_estimators"])
            if "max_depth" in params:
                train_params["max_depth"] = int(params["max_depth"])
            if "learning_rate" in params:
                train_params["eta"] = float(params["learning_rate"])
            if "random_state" in params:
                train_params["seed"] = int(params["random_state"])
            for k, v in params.items():
                if k not in ("n_estimators", "max_depth", "learning_rate", "random_state"):
                    train_params[k] = v

        x_arr = np.array([row.features for row in dataset], dtype=np.float32)
        y_arr = np.array([row.target_value for row in dataset], dtype=np.float32)

        dtrain = xgb.DMatrix(x_arr, label=y_arr, feature_names=FEATURE_NAMES)
        booster = xgb.train(train_params, dtrain, num_boost_round=n_rounds)

        reported_params = dict(train_params)
        reported_params["n_estimators"] = n_rounds
        reported_params["learning_rate"] = train_params["eta"]
        return cls(booster=booster, params=reported_params)

    def forecast_recursive(
        self,
        history: list[DemandPoint],
        item_attr: ItemAttributes,
        horizon: int,
    ) -> list[float]:
        """Produce recursive multi-step forecast for horizon weeks."""
        if len(history) < 8:
            raise ValueError("Need at least 8 historical points for XGBoost forecast")
        if horizon <= 0:
            return []

        # Copy history so we can append recursive predictions
        sim_history = list(history)
        preds: list[float] = []

        for _h in range(1, horizon + 1):
            next_date = sim_history[-1].period_start + timedelta(days=7)
            # Create a placeholder point for next_date so build_features_for_index extracts features
            dummy_target = DemandPoint(period_start=next_date, quantity=0.0)
            sim_history.append(dummy_target)
            idx = len(sim_history) - 1

            row = build_features_for_index(sim_history, idx, item_attr)
            assert row.max_feature_date < row.target_date

            x_vec = np.array([row.features], dtype=np.float32)
            dmatrix = xgb.DMatrix(x_vec, feature_names=FEATURE_NAMES)
            pred_val = float(self.booster.predict(dmatrix)[0])
            pred_val = max(0.0, pred_val)
            preds.append(pred_val)

            # Replace dummy target quantity with predicted value
            sim_history[-1] = DemandPoint(period_start=next_date, quantity=pred_val)

        return preds
