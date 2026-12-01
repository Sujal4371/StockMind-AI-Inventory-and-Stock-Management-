"""Service layer for Demand Forecasting (Phase 4, Module C)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import not_found
from app.engines.forecasting import (
    DemandPoint,
    GlobalXGBoostModel,
    ItemAttributes,
    ItemForecastResult,
    build_dataset,
    build_weekly_history_from_outflows,
    select_best_model_for_item,
)
from app.forecasting import repository
from app.forecasting.models import ForecastRun
from app.forecasting.schemas import (
    ActiveForecastOut,
    DemandHistoryResponse,
    DemandPointOut,
    ForecastModelOut,
    ForecastRunDetail,
    ForecastRunOut,
    ForecastValueOut,
)
from app.inventory.models import Item
from app.platform.audit import record_audit

CODE_VERSION = "0.4.0"


async def rebuild_demand_history(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_ids: Sequence[uuid.UUID] | None = None,
) -> tuple[int, int]:
    """Rebuild demand history from ledger outflows (FR-FCST-01, FCST-01).

    Returns (items_processed, weeks_created).
    """
    outflows, stockout_dates = await repository.get_outflow_records(db, org_id, item_ids)

    # If specific items were requested, process those; else process items with outflows
    if item_ids:
        target_item_ids = list(item_ids)
    else:
        target_item_ids = sorted(
            list({r.item_id for r in outflows} | {i_id for i_id, _ in stockout_dates})
        )

    total_weeks = 0
    items_count = 0

    for i_id in target_item_ids:
        item_outflows = [r for r in outflows if r.item_id == i_id]
        item_stockouts = [d for item_key, d in stockout_dates if item_key == i_id]

        points = build_weekly_history_from_outflows(
            outflows=item_outflows,
            stockout_dates=item_stockouts,
            fill_gap_zeros=True,
        )
        if points:
            saved = await repository.upsert_demand_history_points(
                db=db,
                org_id=org_id,
                item_id=i_id,
                points=points,
                source="ledger",
            )
            total_weeks += saved
            items_count += 1

    await db.commit()
    return items_count, total_weeks


async def execute_forecast_run(
    db: AsyncSession,
    org_id: uuid.UUID,
    triggered_by: uuid.UUID | None,
    item_ids: Sequence[uuid.UUID] | None = None,
    horizon_weeks: int = 12,
    rebuild_history: bool = False,
    job_id: uuid.UUID | None = None,
) -> ForecastRun:
    """Execute end-to-end forecasting pipeline for items in scope.

    1. Optionally rebuild demand history.
    2. Create forecast_run record.
    3. Load history per item.
    4. Fit global XGBoost model across eligible items.
    5. Run rolling-origin backtests and honest selection per item.
    6. Save models and values, activate winning models.
    """
    if rebuild_history:
        await rebuild_demand_history(db, org_id, item_ids)

    run = await repository.create_forecast_run(
        db=db,
        org_id=org_id,
        triggered_by=triggered_by,
        horizon_weeks=horizon_weeks,
        code_version=CODE_VERSION,
        job_id=job_id,
    )

    try:
        items_attr = await repository.get_items_attributes(db, org_id, item_ids)
        if not items_attr:
            await repository.complete_forecast_run(
                db, run.id, status="completed", error_message="No active items in scope"
            )
            await db.commit()
            return run

        # Load history for each item
        items_history: list[tuple[ItemAttributes, list[DemandPoint]]] = []
        for attr in items_attr:
            dh_records = await repository.get_demand_history_for_item(db, org_id, attr.item_id)
            pts = [
                DemandPoint(
                    period_start=rec.period_start,
                    quantity=float(rec.quantity),
                    censored=rec.censored,
                )
                for rec in dh_records
            ]
            items_history.append((attr, pts))

        # Train global XGBoost if there are items with sufficient data (>= 26 weeks)
        global_xgb: GlobalXGBoostModel | None = None
        eligible_items = [(attr, pts) for attr, pts in items_history if len(pts) >= 26]
        if eligible_items:
            dataset = build_dataset(eligible_items)
            if len(dataset) >= 16:
                global_xgb = GlobalXGBoostModel.fit(dataset)

        # Run pure model backtest and selection for each item
        results: list[ItemForecastResult] = []
        for attr, pts in items_history:
            item_res = select_best_model_for_item(
                item_attr=attr,
                history=pts,
                horizon=horizon_weeks,
                global_xgb=global_xgb,
            )
            results.append(item_res)

        # Persist results in DB
        await repository.save_item_forecast_results(db, org_id, run.id, results)

        await repository.complete_forecast_run(db, run.id, status="completed")
        await record_audit(
            db=db,
            org_id=org_id,
            user_id=triggered_by,
            actor_type="user" if triggered_by else "system",
            action="forecast.run_completed",
            entity_type="forecast_run",
            entity_id=run.id,
            after={
                "horizon_weeks": horizon_weeks,
                "items_count": len(items_attr),
                "code_version": CODE_VERSION,
            },
        )
        await db.commit()
        return run

    except Exception as exc:
        await repository.complete_forecast_run(db, run.id, status="failed", error_message=str(exc))
        await db.commit()
        raise


async def get_demand_history(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
) -> DemandHistoryResponse:
    """Retrieve history points with item details."""
    item_res = await db.execute(select(Item).where(Item.org_id == org_id, Item.id == item_id))
    item = item_res.scalar_one_or_none()
    if not item:
        raise not_found(f"Item {item_id}")

    history = await repository.get_demand_history_for_item(db, org_id, item_id)
    pts = [
        DemandPointOut(
            period_start=h.period_start,
            quantity=h.quantity,
            censored=h.censored,
            source=h.source,
        )
        for h in history
    ]
    return DemandHistoryResponse(
        item_id=item.id,
        sku=item.sku,
        item_name=item.name,
        points=pts,
    )


async def get_active_forecast(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
) -> ActiveForecastOut:
    """Get active forecast model and values for an item (FR-FCST-09, FCST-07)."""
    item_res = await db.execute(select(Item).where(Item.org_id == org_id, Item.id == item_id))
    item = item_res.scalar_one_or_none()
    if not item:
        raise not_found(f"Item {item_id}")

    history_records = await repository.get_demand_history_for_item(db, org_id, item_id)
    history_count = len(history_records)

    active_model = await repository.get_active_model_for_item(db, org_id, item_id)
    if not active_model:
        tier = "INSUFFICIENT" if history_count < 8 else ("LOW" if history_count < 26 else "MEDIUM")
        return ActiveForecastOut(
            item_id=item.id,
            sku=item.sku,
            item_name=item.name,
            model_id=None,
            run_id=None,
            model_type=None,
            confidence_tier=tier,
            metrics=None,
            selection_reason="No forecast model has been trained or activated yet",
            is_active=False,
            history_count=history_count,
            values=[],
        )

    vals = [
        ForecastValueOut(
            period_start=v.period_start,
            horizon_step=v.horizon_step,
            point=v.point,
            p10=v.p10,
            p90=v.p90,
        )
        for v in sorted(active_model.values, key=lambda x: x.horizon_step)
    ]

    return ActiveForecastOut(
        item_id=item.id,
        sku=item.sku,
        item_name=item.name,
        model_id=active_model.id,
        run_id=active_model.run_id,
        model_type=active_model.model_type,
        confidence_tier=active_model.confidence_tier,
        metrics=active_model.metrics,
        selection_reason=active_model.selection_reason,
        is_active=True,
        history_count=history_count,
        values=vals,
    )


async def activate_model(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
    model_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
) -> ActiveForecastOut:
    """Pin/activate a specific model version for an item (FR-FCST-09, FCST-07)."""
    model = await repository.set_active_model(db, org_id, item_id, model_id)
    if not model:
        raise not_found(f"ForecastModel {model_id}")

    await record_audit(
        db=db,
        org_id=org_id,
        user_id=actor_id,
        actor_type="user" if actor_id else "system",
        action="forecast.model_activated",
        entity_type="forecast_model",
        entity_id=model.id,
        after={
            "item_id": str(item_id),
            "model_type": model.model_type,
            "run_id": str(model.run_id),
        },
    )
    await db.commit()

    return await get_active_forecast(db, org_id, item_id)


async def get_forecast_run_detail(
    db: AsyncSession,
    org_id: uuid.UUID,
    run_id: uuid.UUID,
) -> ForecastRunDetail:
    """Get forecast run details and leaderboard of models."""
    run = await repository.get_forecast_run(db, org_id, run_id)
    if not run:
        raise not_found(f"ForecastRun {run_id}")

    run_out = ForecastRunOut(
        id=run.id,
        status=run.status,
        horizon_weeks=run.horizon_weeks,
        code_version=run.code_version,
        job_id=run.job_id,
        error_message=run.error_message,
        created_at=run.created_at,
        completed_at=run.completed_at,
    )

    models_out = [
        ForecastModelOut(
            id=m.id,
            run_id=m.run_id,
            item_id=m.item_id,
            model_type=m.model_type,
            params=m.params,
            features=m.features,
            train_start=m.train_start,
            train_end=m.train_end,
            n_points=m.n_points,
            metrics=m.metrics,
            baseline_wape=m.baseline_wape,
            confidence_tier=m.confidence_tier,
            selected=m.selected,
            selection_reason=m.selection_reason,
            is_active=m.is_active,
            created_at=m.created_at,
            values=[
                ForecastValueOut(
                    period_start=v.period_start,
                    horizon_step=v.horizon_step,
                    point=v.point,
                    p10=v.p10,
                    p90=v.p90,
                )
                for v in sorted(m.values, key=lambda x: x.horizon_step)
            ],
        )
        for m in run.models
    ]

    return ForecastRunDetail(run=run_out, models=models_out)
