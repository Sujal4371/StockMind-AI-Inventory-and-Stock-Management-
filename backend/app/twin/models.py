"""SQLAlchemy ORM models for Digital Twin simulation (Phase 1 §8.8, §9)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class SimulationSnapshot(Base):
    """Immutable snapshot of the operational state for a tenant (Phase 1 §9.2)."""

    __tablename__ = "simulation_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    order_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snapshot_data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    runs: Mapped[list[SimulationRun]] = relationship(
        "SimulationRun", back_populates="snapshot", cascade="all, delete-orphan"
    )

    __table_args__ = (Index("ix_simulation_snapshots_org_hash", "org_id", "content_hash"),)


class SimulationScenario(Base):
    """Saved scenario definition with horizon, options and modifications (Phase 1 §9.2)."""

    __tablename__ = "simulation_scenarios"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    horizon_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    modifications: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    runs: Mapped[list[SimulationRun]] = relationship("SimulationRun", back_populates="scenario")

    __table_args__ = (Index("ix_simulation_scenarios_org_name", "org_id", "name"),)


class SimulationRun(Base):
    """Execution of a scenario definition on a snapshot (Phase 1 §8.8)."""

    __tablename__ = "simulation_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    scenario_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_scenarios.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="Simulation Run")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="succeeded")
    mode: Mapped[str] = mapped_column(String(30), nullable=False, default="deterministic")
    engine_version: Mapped[str] = mapped_column(String(30), nullable=False, default="twin-1.0.0")
    input_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    result_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    result_data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    snapshot: Mapped[SimulationSnapshot] = relationship("SimulationSnapshot", back_populates="runs")
    scenario: Mapped[SimulationScenario | None] = relationship(
        "SimulationScenario", back_populates="runs"
    )

    __table_args__ = (
        Index("ix_simulation_runs_org_snapshot", "org_id", "snapshot_id"),
        Index("ix_simulation_runs_org_created", "org_id", "created_at"),
    )
