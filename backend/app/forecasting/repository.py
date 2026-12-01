"""Database access repository for Demand Forecasting (Phase 4, Module C)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import and_, desc, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.alerts.models import Alert, AlertRule
from app.engines.forecasting.history_builder import OutflowRecord
from app.engines.forecasting.types import (
    DemandPoint,
    ItemAttributes,
    ItemForecastResult,
)
from app.forecasting.models import (
    DemandHistory,
    ForecastModel,
    ForecastRun,
    ForecastValue,
)
from app.inventory.models import Item, StockTransaction, TxnType


async def get_outflow_records(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_ids: Sequence[uuid.UUID] | None = None,
) -> tuple[list[OutflowRecord], set[tuple[uuid.UUID, date]]]:
    """Fetch relevant ledger outflows and stockout dates for demand history building."""
    # Outflow transactions:
    # 1. Sales issues: txn_type == issue with reference_type == sales
    # 2. Production consumption: txn_type == production_consumption
    query = (
        select(
            StockTransaction.item_id,
            StockTransaction.occurred_at,
            StockTransaction.quantity,
            StockTransaction.balance_after,
            StockTransaction.txn_type,
            StockTransaction.reference_type,
        )
        .where(
            StockTransaction.org_id == org_id,
            or_(
                and_(
                    StockTransaction.txn_type == TxnType.ISSUE,
                    StockTransaction.reference_type == "sales",
                ),
                StockTransaction.txn_type == TxnType.PRODUCTION_CONSUMPTION,
            ),
        )
        .order_by(StockTransaction.occurred_at.asc())
    )
    if item_ids:
        query = query.where(StockTransaction.item_id.in_(item_ids))

    res = await db.execute(query)
    outflows = [
        OutflowRecord(
            item_id=row.item_id,
            occurred_at=row.occurred_at,
            quantity=float(row.quantity),
            balance_after=float(row.balance_after),
            txn_type=str(row.txn_type),
            reference_type=str(row.reference_type) if row.reference_type else None,
        )
        for row in res.fetchall()
    ]

    # Also detect stockout alerts or transactions reaching 0 balance
    # AlertRule: LOW_STOCK, BELOW_SAFETY, or stockout
    stockout_query = select(Alert.item_id, Alert.created_at).where(
        Alert.org_id == org_id,
        Alert.rule.in_([AlertRule.BELOW_SAFETY, AlertRule.LOW_STOCK]),
        Alert.item_id.is_not(None),
    )
    if item_ids:
        stockout_query = stockout_query.where(Alert.item_id.in_(item_ids))

    stockout_res = await db.execute(stockout_query)
    stockout_dates = {
        (row.item_id, row.created_at.date() - timedelta(days=row.created_at.date().weekday()))
        for row in stockout_res.fetchall()
        if row.item_id is not None
    }

    return outflows, stockout_dates


async def upsert_demand_history_points(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
    points: Sequence[DemandPoint],
    source: str = "ledger",
) -> int:
    """Upsert weekly demand history points for an item."""
    if not points:
        return 0

    count = 0
    for p in points:
        stmt = (
            pg_insert(DemandHistory)
            .values(
                id=uuid.uuid4(),
                org_id=org_id,
                item_id=item_id,
                period_start=p.period_start,
                period_type="week",
                quantity=Decimal(str(round(p.quantity, 4))),
                source=source,
                censored=p.censored,
            )
            .on_conflict_do_update(
                index_elements=["org_id", "item_id", "period_type", "period_start"],
                set_={
                    "quantity": Decimal(str(round(p.quantity, 4))),
                    "censored": p.censored,
                    "source": source,
                },
            )
        )
        await db.execute(stmt)
        count += 1
    return count


async def get_demand_history_for_item(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
) -> list[DemandHistory]:
    """Retrieve full weekly demand history for an item, sorted ascending by date."""
    res = await db.execute(
        select(DemandHistory)
        .where(DemandHistory.org_id == org_id, DemandHistory.item_id == item_id)
        .order_by(DemandHistory.period_start.asc())
    )
    return list(res.scalars().all())


async def get_items_attributes(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_ids: Sequence[uuid.UUID] | None = None,
) -> list[ItemAttributes]:
    """Retrieve item attributes for feature extraction."""
    query = select(Item).where(Item.org_id == org_id, Item.is_active.is_(True))
    if item_ids:
        query = query.where(Item.id.in_(item_ids))
    res = await db.execute(query)
    return [
        ItemAttributes(
            item_id=item.id,
            sku=item.sku,
            name=item.name,
            category_id=item.category_id,
            standard_cost=float(item.standard_cost or 0.0),
            item_type=str(item.item_type),
        )
        for item in res.scalars().all()
    ]


async def create_forecast_run(
    db: AsyncSession,
    org_id: uuid.UUID,
    triggered_by: uuid.UUID | None,
    horizon_weeks: int = 12,
    code_version: str = "0.4.0",
    job_id: uuid.UUID | None = None,
) -> ForecastRun:
    """Create a new forecast run record."""
    run = ForecastRun(
        id=uuid.uuid4(),
        org_id=org_id,
        status="running",
        triggered_by=triggered_by,
        horizon_weeks=horizon_weeks,
        code_version=code_version,
        job_id=job_id,
        created_at=datetime.now(UTC),
    )
    db.add(run)
    await db.flush()
    return run


async def complete_forecast_run(
    db: AsyncSession,
    run_id: uuid.UUID,
    status: str = "completed",
    error_message: str | None = None,
) -> None:
    """Mark a forecast run completed or failed."""
    await db.execute(
        update(ForecastRun)
        .where(ForecastRun.id == run_id)
        .values(
            status=status,
            error_message=error_message,
            completed_at=datetime.now(UTC),
        )
    )


async def get_forecast_run(
    db: AsyncSession,
    org_id: uuid.UUID,
    run_id: uuid.UUID,
) -> ForecastRun | None:
    """Get forecast run with all evaluated models and forecast values."""
    res = await db.execute(
        select(ForecastRun)
        .where(ForecastRun.org_id == org_id, ForecastRun.id == run_id)
        .options(
            selectinload(ForecastRun.models).selectinload(ForecastModel.values),
        )
    )
    return res.scalar_one_or_none()


async def list_forecast_runs(
    db: AsyncSession,
    org_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
) -> list[ForecastRun]:
    """List forecast runs ordered newest first."""
    res = await db.execute(
        select(ForecastRun)
        .where(ForecastRun.org_id == org_id)
        .order_by(desc(ForecastRun.created_at))
        .limit(limit)
        .offset(offset)
    )
    return list(res.scalars().all())


async def save_item_forecast_results(
    db: AsyncSession,
    org_id: uuid.UUID,
    run_id: uuid.UUID,
    item_results: Sequence[ItemForecastResult],
) -> None:
    """Persist evaluated models and values, activating the selected model per item."""
    for item_res in item_results:
        item_id = item_res.item_id
        if not item_res.all_models:
            continue

        # If a model was selected, deactivate any previous active model for this item
        selected_model_type = (
            item_res.selected_model.model_type if item_res.selected_model else None
        )
        if selected_model_type:
            await db.execute(
                update(ForecastModel)
                .where(
                    ForecastModel.org_id == org_id,
                    ForecastModel.item_id == item_id,
                    ForecastModel.is_active.is_(True),
                )
                .values(is_active=False)
            )

        for m_eval in item_res.all_models:
            is_active = m_eval.selected
            model_id = uuid.uuid4()
            model_orm = ForecastModel(
                id=model_id,
                org_id=org_id,
                run_id=run_id,
                item_id=item_id,
                model_type=m_eval.model_type,
                params=m_eval.params,
                features=m_eval.features,
                train_start=m_eval.train_start,
                train_end=m_eval.train_end,
                n_points=m_eval.n_points,
                metrics=m_eval.metrics.to_dict(),
                baseline_wape=(
                    Decimal(str(round(m_eval.baseline_wape, 6)))
                    if m_eval.baseline_wape is not None
                    else None
                ),
                confidence_tier=m_eval.confidence_tier.value,
                selected=m_eval.selected,
                selection_reason=m_eval.selection_reason,
                is_active=is_active,
                created_at=datetime.now(UTC),
            )
            db.add(model_orm)
            await db.flush()

            # Save values
            for val in m_eval.values:
                val_orm = ForecastValue(
                    id=uuid.uuid4(),
                    org_id=org_id,
                    forecast_model_id=model_id,
                    item_id=item_id,
                    period_start=val.period_start,
                    horizon_step=val.horizon_step,
                    point=Decimal(str(round(val.point, 4))),
                    p10=Decimal(str(round(val.p10, 4))),
                    p90=Decimal(str(round(val.p90, 4))),
                    created_at=datetime.now(UTC),
                )
                db.add(val_orm)


async def get_active_model_for_item(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
) -> ForecastModel | None:
    """Get the currently active ForecastModel for an item."""
    res = await db.execute(
        select(ForecastModel)
        .where(
            ForecastModel.org_id == org_id,
            ForecastModel.item_id == item_id,
            ForecastModel.is_active.is_(True),
        )
        .options(selectinload(ForecastModel.values))
    )
    return res.scalar_one_or_none()


async def set_active_model(
    db: AsyncSession,
    org_id: uuid.UUID,
    item_id: uuid.UUID,
    model_id: uuid.UUID,
) -> ForecastModel | None:
    """Activate a specific model version for an item, deactivating others."""
    # Verify model belongs to org and item
    target = await db.execute(
        select(ForecastModel).where(
            ForecastModel.org_id == org_id,
            ForecastModel.id == model_id,
            ForecastModel.item_id == item_id,
        )
    )
    model = target.scalar_one_or_none()
    if not model:
        return None

    # Deactivate current active model
    await db.execute(
        update(ForecastModel)
        .where(
            ForecastModel.org_id == org_id,
            ForecastModel.item_id == item_id,
            ForecastModel.is_active.is_(True),
        )
        .values(is_active=False)
    )

    # Activate requested model
    model.is_active = True
    await db.flush()
    return model
