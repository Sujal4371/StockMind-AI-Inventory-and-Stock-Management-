"""ORM models for Demand Forecasting (Phase 4, Module C)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _now() -> datetime:
    return datetime.now(UTC)


class DemandHistory(Base):
    """Weekly demand history per item, built from ledger outflows (FR-FCST-01)."""

    __tablename__ = "demand_history"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "item_id", "period_type", "period_start", name="uq_demand_history_period"
        ),
        Index("ix_demand_history_org_item_period", "org_id", "item_id", "period_start"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("items.id", ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_type: Mapped[str] = mapped_column(String(16), nullable=False, default="week")
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="ledger")
    censored: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )


class ForecastRun(Base):
    """A batch or triggered forecasting execution (FR-FCST-09, FR-FCST-10)."""

    __tablename__ = "forecast_runs"
    __table_args__ = (Index("ix_forecast_runs_org_created", "org_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    triggered_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    horizon_weeks: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    code_version: Mapped[str] = mapped_column(String(32), nullable=False, default="0.4.0")
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    models: Mapped[list[ForecastModel]] = relationship(
        "ForecastModel", back_populates="run", cascade="all, delete-orphan"
    )


class ForecastModel(Base):
    """An evaluated model candidate for an item within a run (FR-FCST-09)."""

    __tablename__ = "forecast_models"
    __table_args__ = (
        Index(
            "uq_forecast_models_active",
            "org_id",
            "item_id",
            unique=True,
            postgresql_where=sa.text("is_active IS TRUE"),
        ),
        Index("ix_forecast_models_org_run_item", "org_id", "run_id", "item_id"),
        Index("ix_forecast_models_org_item_active", "org_id", "item_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("forecast_runs.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("items.id", ondelete="CASCADE"), nullable=False
    )
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    features: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    train_start: Mapped[date] = mapped_column(Date, nullable=False)
    train_end: Mapped[date] = mapped_column(Date, nullable=False)
    n_points: Mapped[int] = mapped_column(Integer, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    baseline_wape: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    confidence_tier: Mapped[str] = mapped_column(String(16), nullable=False)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )

    run: Mapped[ForecastRun] = relationship("ForecastRun", back_populates="models")
    values: Mapped[list[ForecastValue]] = relationship(
        "ForecastValue", back_populates="model", cascade="all, delete-orphan"
    )


class ForecastValue(Base):
    """Point prediction and empirical P10-P90 interval for a step (FR-FCST-06)."""

    __tablename__ = "forecast_values"
    __table_args__ = (
        UniqueConstraint(
            "forecast_model_id", "period_start", name="uq_forecast_values_model_period"
        ),
        Index("ix_forecast_values_org_item_period", "org_id", "item_id", "period_start"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    forecast_model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("forecast_models.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("items.id", ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    horizon_step: Mapped[int] = mapped_column(Integer, nullable=False)
    point: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    p10: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    p90: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )

    model: Mapped[ForecastModel] = relationship("ForecastModel", back_populates="values")
