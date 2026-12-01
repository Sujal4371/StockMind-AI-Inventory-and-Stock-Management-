"""Production: lines and calendars, versioned single-level BOMs, production orders and
their material lines.

A production order's material lines double as its stock reservations: reserved_qty is the
quantity of that component currently ring-fenced in the order's warehouse, and the sum over
all orders equals inventory_balances.reserved (checked by a reconciliation test). This
replaces the separate stock_reservations table sketched in Phase 1 §7.3, because in the MVP
only production orders reserve stock; keeping one row avoids two copies of the same fact.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import (
    FACTOR,
    PCT,
    QTY,
    DataSource,
    created_at_col,
    data_source_enum,
    org_fk,
    pg_enum,
    updated_at_col,
    uuid_pk,
)
from app.database import Base


class ProductionStatus(enum.StrEnum):
    DRAFT = "draft"
    PLANNED = "planned"
    RELEASED = "released"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


OPEN_PRODUCTION_STATUSES = frozenset(
    {ProductionStatus.PLANNED, ProductionStatus.RELEASED, ProductionStatus.IN_PROGRESS}
)

production_status_enum = pg_enum(ProductionStatus, "production_status")


class ProductionLine(Base):
    __tablename__ = "production_lines"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "code"),
        CheckConstraint("capacity_units_per_day > 0", name="capacity_positive"),
        CheckConstraint(
            "cardinality(working_days) BETWEEN 1 AND 7 "
            "AND working_days <@ ARRAY[1,2,3,4,5,6,7]::smallint[]",
            name="working_days_valid",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(255))
    capacity_units_per_day: Mapped[Decimal] = mapped_column(QTY)
    working_days: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), server_default=text("'{1,2,3,4,5,6}'::smallint[]")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", default=True)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class Holiday(Base):
    """A non-working day for every line (line_id NULL) or for one line."""

    __tablename__ = "holidays"
    __table_args__ = (
        UniqueConstraint("org_id", "date", "line_id", postgresql_nulls_not_distinct=True),
        ForeignKeyConstraint(
            ["org_id", "line_id"],
            ["production_lines.org_id", "production_lines.id"],
            ondelete="CASCADE",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    date: Mapped[date] = mapped_column(Date)
    name: Mapped[str] = mapped_column(String(100))
    line_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()


class Bom(Base):
    """Bill of materials header. Lines give component quantities per `output_quantity`
    units of the output item. One active version per item."""

    __tablename__ = "boms"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "item_id", "version"),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        Index(
            "uq_boms_active_item",
            "org_id",
            "item_id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
        CheckConstraint("output_quantity > 0", name="output_quantity_positive"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(Integer)
    output_quantity: Mapped[Decimal] = mapped_column(QTY, server_default="1", default=Decimal(1))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    notes: Mapped[str | None] = mapped_column(Text)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()


class BomLine(Base):
    __tablename__ = "bom_lines"
    __table_args__ = (
        UniqueConstraint("bom_id", "component_item_id"),
        UniqueConstraint("bom_id", "line_no"),
        ForeignKeyConstraint(["org_id", "bom_id"], ["boms.org_id", "boms.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["org_id", "component_item_id"], ["items.org_id", "items.id"]),
        Index(None, "org_id", "component_item_id"),
        CheckConstraint("qty_per_output > 0", name="qty_positive"),
        CheckConstraint("scrap_pct >= 0 AND scrap_pct < 100", name="scrap_range"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    bom_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    line_no: Mapped[int] = mapped_column(Integer)
    component_item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    qty_per_output: Mapped[Decimal] = mapped_column(QTY)
    scrap_pct: Mapped[Decimal] = mapped_column(PCT, server_default="0", default=Decimal(0))
    notes: Mapped[str | None] = mapped_column(String(255))


class ProductionOrder(Base):
    __tablename__ = "production_orders"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "number"),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "bom_id"], ["boms.org_id", "boms.id"]),
        ForeignKeyConstraint(
            ["org_id", "line_id"], ["production_lines.org_id", "production_lines.id"]
        ),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        Index(None, "org_id", "status"),
        Index(None, "org_id", "planned_start"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "quantity_completed >= 0 AND quantity_completed <= quantity", name="completed_range"
        ),
        CheckConstraint("planned_end >= planned_start", name="planned_window"),
        CheckConstraint("priority BETWEEN 1 AND 5", name="priority_range"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    number: Mapped[str] = mapped_column(String(32))
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    bom_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # frozen at release
    line_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))  # materials and output
    quantity: Mapped[Decimal] = mapped_column(QTY)
    quantity_completed: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    planned_start: Mapped[date] = mapped_column(Date)
    planned_end: Mapped[date] = mapped_column(Date)
    priority: Mapped[int] = mapped_column(SmallInteger, server_default="3", default=3)
    status: Mapped[ProductionStatus] = mapped_column(
        production_status_enum,
        server_default=ProductionStatus.PLANNED.value,
        default=ProductionStatus.PLANNED,
    )
    notes: Mapped[str | None] = mapped_column(Text)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(String(500))
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class ProductionOrderMaterial(Base):
    """A component line of a released order: requirement, reservation and consumption."""

    __tablename__ = "production_order_materials"
    __table_args__ = (
        UniqueConstraint("production_order_id", "item_id"),
        ForeignKeyConstraint(
            ["org_id", "production_order_id"],
            ["production_orders.org_id", "production_orders.id"],
            name="fk_po_materials_production_order",
        ),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        Index(None, "org_id", "item_id", "warehouse_id"),
        CheckConstraint(
            "qty_per_unit > 0 AND gross_qty >= 0 AND reserved_qty >= 0 AND issued_qty >= 0",
            name="valid_quantities",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    production_order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    qty_per_unit: Mapped[Decimal] = mapped_column(FACTOR)  # incl. scrap, per output unit
    gross_qty: Mapped[Decimal] = mapped_column(QTY)  # for the order quantity
    reserved_qty: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    issued_qty: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    updated_at: Mapped[datetime] = updated_at_col()
