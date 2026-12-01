"""Inventory: units, categories, items, warehouses, stock policies, balances and the ledger.

Tenant isolation: every table has org_id (uoms: NULL for the global seeded units) and
children reference parents through composite (org_id, id) foreign keys, so a row can never
point into another tenant. Row-Level Security is enabled on all of them in migration 0002.

The ledger (stock_transactions) is immutable: a trigger rejects UPDATE/DELETE and the app
role has no such privileges. inventory_balances holds one row per (item, warehouse) with
CHECK (on_hand >= 0) as the last line of defence against negative stock.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import (
    FACTOR,
    PRICE,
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


class ItemType(enum.StrEnum):
    RAW_MATERIAL = "raw_material"
    PACKAGING = "packaging"
    CONSUMABLE = "consumable"
    SEMI_FINISHED = "semi_finished"
    FINISHED_GOOD = "finished_good"


class TxnType(enum.StrEnum):
    OPENING_BALANCE = "opening_balance"
    PURCHASE_RECEIPT = "purchase_receipt"  # only via goods receipts
    PRODUCTION_OUTPUT = "production_output"
    PRODUCTION_CONSUMPTION = "production_consumption"
    ISSUE = "issue"  # to sales or other use outside production
    TRANSFER_OUT = "transfer_out"
    TRANSFER_IN = "transfer_in"
    ADJUSTMENT_IN = "adjustment_in"
    ADJUSTMENT_OUT = "adjustment_out"
    SCRAP = "scrap"


INBOUND_TYPES = frozenset(
    {
        TxnType.OPENING_BALANCE,
        TxnType.PURCHASE_RECEIPT,
        TxnType.PRODUCTION_OUTPUT,
        TxnType.TRANSFER_IN,
        TxnType.ADJUSTMENT_IN,
    }
)


class ReasonCode(enum.StrEnum):
    COUNT_CORRECTION = "count_correction"
    DAMAGE = "damage"
    EXPIRY = "expiry"
    FOUND = "found"
    REVERSAL = "reversal"
    OTHER = "other"


item_type_enum = pg_enum(ItemType, "item_type")
txn_type_enum = pg_enum(TxnType, "stock_txn_type")
reason_code_enum = pg_enum(ReasonCode, "stock_reason_code")


class Uom(Base):
    """Unit of measure. org_id NULL = a global unit seeded by the migration."""

    __tablename__ = "uoms"
    __table_args__ = (
        Index("uq_uoms_global_code", "code", unique=True, postgresql_where=text("org_id IS NULL")),
        Index(
            "uq_uoms_org_code",
            "org_id",
            "code",
            unique=True,
            postgresql_where=text("org_id IS NOT NULL"),
        ),
        CheckConstraint("code ~ '^[a-z0-9_]{1,16}$'", name="code_format"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id")
    )
    code: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(64))
    dimension: Mapped[str] = mapped_column(String(16))  # mass, length, count, volume, area
    created_at: Mapped[datetime] = created_at_col()


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "parent_id", "name", postgresql_nulls_not_distinct=True),
        ForeignKeyConstraint(["org_id", "parent_id"], ["categories.org_id", "categories.id"]),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="not_own_parent"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = created_at_col()


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "sku"),
        ForeignKeyConstraint(["org_id", "category_id"], ["categories.org_id", "categories.id"]),
        Index(None, "org_id", "item_type"),
        Index(None, "org_id", "category_id"),
        CheckConstraint("standard_cost >= 0", name="standard_cost_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    sku: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    item_type: Mapped[ItemType] = mapped_column(item_type_enum)
    category_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    base_uom_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("uoms.id"))
    standard_cost: Mapped[Decimal] = mapped_column(PRICE, server_default="0", default=Decimal(0))
    description: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", default=dict)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", default=True)
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class ItemUomConversion(Base):
    """1 <uom> = factor_to_base × the item's base unit (e.g. 1 bag = 50 kg)."""

    __tablename__ = "item_uom_conversions"
    __table_args__ = (
        UniqueConstraint("item_id", "uom_id"),
        ForeignKeyConstraint(
            ["org_id", "item_id"], ["items.org_id", "items.id"], ondelete="CASCADE"
        ),
        CheckConstraint("factor_to_base > 0", name="factor_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    uom_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("uoms.id"))
    factor_to_base: Mapped[Decimal] = mapped_column(FACTOR)
    created_at: Mapped[datetime] = created_at_col()


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (UniqueConstraint("org_id", "id"), UniqueConstraint("org_id", "code"))

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", default=True)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class StockPolicy(Base):
    """Reorder level, safety stock and limits for one item in one warehouse."""

    __tablename__ = "stock_policies"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        CheckConstraint(
            "reorder_level >= 0 AND safety_stock >= 0 "
            "AND (max_stock IS NULL OR max_stock >= reorder_level) "
            "AND (reorder_qty IS NULL OR reorder_qty > 0)",
            name="valid_levels",
        ),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), primary_key=True
    )
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    reorder_level: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    safety_stock: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    max_stock: Mapped[Decimal | None] = mapped_column(QTY)
    reorder_qty: Mapped[Decimal | None] = mapped_column(QTY)
    updated_at: Mapped[datetime] = updated_at_col()


class InventoryBalance(Base):
    """Current stock of one item in one warehouse. Changed only by the ledger service."""

    __tablename__ = "inventory_balances"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        CheckConstraint("on_hand >= 0", name="on_hand_non_negative"),
        CheckConstraint("reserved >= 0 AND reserved <= on_hand", name="reserved_within_on_hand"),
        Index(None, "org_id", "warehouse_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), primary_key=True
    )
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    on_hand: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    reserved: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    updated_at: Mapped[datetime] = updated_at_col()


class StockTransaction(Base):
    """Immutable ledger row. quantity > 0; direction +1 (in) or -1 (out)."""

    __tablename__ = "stock_transactions"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        ForeignKeyConstraint(
            ["org_id", "reversal_of_id"], ["stock_transactions.org_id", "stock_transactions.id"]
        ),
        UniqueConstraint("reversal_of_id"),  # a row can be reversed at most once
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("direction IN (-1, 1)", name="direction_valid"),
        CheckConstraint("balance_after >= 0", name="balance_after_non_negative"),
        Index(None, "org_id", "item_id", "occurred_at"),
        Index(None, "org_id", "warehouse_id", "occurred_at"),
        Index(None, "org_id", "reference_type", "reference_id"),
        Index(None, "org_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    txn_type: Mapped[TxnType] = mapped_column(txn_type_enum)
    direction: Mapped[int] = mapped_column(SmallInteger)
    quantity: Mapped[Decimal] = mapped_column(QTY)
    balance_after: Mapped[Decimal] = mapped_column(QTY)
    unit_cost: Mapped[Decimal | None] = mapped_column(PRICE)
    reference_type: Mapped[str | None] = mapped_column(String(32))
    reference_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    transfer_group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reversal_of_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reason_code: Mapped[ReasonCode | None] = mapped_column(reason_code_enum)
    notes: Mapped[str | None] = mapped_column(String(500))
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    posted_at: Mapped[datetime] = created_at_col()
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
