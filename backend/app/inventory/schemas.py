"""Inventory API schemas (Phase 1 §8.3, §8.5)."""

from __future__ import annotations

import enum
import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.dbtypes import DataSource
from app.core.types import (
    Factor,
    Money,
    NonNegativeQuantity,
    PositiveQuantity,
    Quantity,
    UnitPrice,
)
from app.inventory.models import ItemType, ReasonCode, TxnType

SKU_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._/-]{0,63}$")
CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")


def normalize_sku(value: str) -> str:
    sku = value.strip().upper()
    if not SKU_PATTERN.match(sku):
        raise ValueError(
            "SKU must be 1–64 characters: letters, digits, '.', '_', '/' or '-', "
            "starting with a letter or digit."
        )
    return sku


def normalize_code(value: str) -> str:
    code = value.strip().upper()
    if not CODE_PATTERN.match(code):
        raise ValueError(
            "Code must be 1–32 characters: letters, digits, '_' or '-', starting with a letter "
            "or digit."
        )
    return code


# ── Small references embedded in other responses ─────────────────────────────


class UomRef(BaseModel):
    id: uuid.UUID
    code: str


class ItemRef(BaseModel):
    id: uuid.UUID
    sku: str
    name: str
    uom: str


class WarehouseRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


# ── Units ────────────────────────────────────────────────────────────────────


class UomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    dimension: str
    is_global: bool


class UomCreate(BaseModel):
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=64)
    dimension: Literal["mass", "length", "area", "volume", "count"]

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        v = v.strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{1,16}", v):
            raise ValueError("Use 1–16 lowercase letters, digits or '_'.")
        return v


class ConversionOut(BaseModel):
    uom_id: uuid.UUID
    uom_code: str
    factor_to_base: Factor


class ConversionIn(BaseModel):
    uom_id: uuid.UUID
    factor_to_base: Factor = Field(description="Base units in one of this unit (1 bag = 50 kg).")


# ── Categories ───────────────────────────────────────────────────────────────


class CategoryOut(BaseModel):
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None
    path: str
    depth: int


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    parent_id: uuid.UUID | None = None


# ── Items ────────────────────────────────────────────────────────────────────


class ItemOut(BaseModel):
    id: uuid.UUID
    sku: str
    name: str
    item_type: ItemType
    category_id: uuid.UUID | None
    category_path: str | None
    base_uom: UomRef
    standard_cost: UnitPrice
    description: str | None
    attributes: dict[str, Any]
    data_source: DataSource
    is_active: bool
    version: int
    created_at: datetime
    updated_at: datetime


class ItemCreate(BaseModel):
    sku: str
    name: str = Field(min_length=1, max_length=255)
    item_type: ItemType
    category_id: uuid.UUID | None = None
    base_uom_id: uuid.UUID
    standard_cost: UnitPrice = Decimal(0)
    description: str | None = Field(None, max_length=2000)
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("sku")
    @classmethod
    def _sku(cls, v: str) -> str:
        return normalize_sku(v)

    @field_validator("attributes")
    @classmethod
    def _attrs(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(v) > 30:
            raise ValueError("At most 30 attributes.")
        return v


class ItemUpdate(BaseModel):
    version: int = Field(ge=1)
    sku: str | None = None
    name: str | None = Field(None, min_length=1, max_length=255)
    item_type: ItemType | None = None
    category_id: uuid.UUID | None = None
    base_uom_id: uuid.UUID | None = None
    standard_cost: UnitPrice | None = None
    description: str | None = Field(None, max_length=2000)
    attributes: dict[str, Any] | None = None
    is_active: bool | None = None

    @field_validator("sku")
    @classmethod
    def _sku(cls, v: str | None) -> str | None:
        return normalize_sku(v) if v is not None else None


class BalanceStatus(enum.StrEnum):
    OK = "OK"
    LOW = "LOW"  # available <= reorder level
    BELOW_SAFETY = "BELOW_SAFETY"  # on hand < safety stock
    OUT = "OUT"  # nothing available
    EMPTY = "EMPTY"  # nothing here and no stock policy: not stocked in this warehouse


class PolicyOut(BaseModel):
    item_id: uuid.UUID
    warehouse: WarehouseRef
    reorder_level: NonNegativeQuantity
    safety_stock: NonNegativeQuantity
    max_stock: NonNegativeQuantity | None
    reorder_qty: PositiveQuantity | None
    updated_at: datetime


class PolicyIn(BaseModel):
    item_id: uuid.UUID
    warehouse_id: uuid.UUID
    reorder_level: NonNegativeQuantity = Decimal(0)
    safety_stock: NonNegativeQuantity = Decimal(0)
    max_stock: NonNegativeQuantity | None = None
    reorder_qty: PositiveQuantity | None = None

    @model_validator(mode="after")
    def _levels(self) -> PolicyIn:
        if self.max_stock is not None and self.max_stock < self.reorder_level:
            raise ValueError("max_stock must be at least the reorder level.")
        return self


class BalanceOut(BaseModel):
    item: ItemRef
    warehouse: WarehouseRef
    on_hand: Quantity
    reserved: Quantity
    available: Quantity
    reorder_level: Quantity | None
    safety_stock: Quantity | None
    status: BalanceStatus
    value: Money
    updated_at: datetime | None


class SupplierOfferSummary(BaseModel):
    supplier_id: uuid.UUID
    supplier_code: str
    supplier_name: str
    unit_price: UnitPrice
    moq_base: NonNegativeQuantity
    lead_time_days: int
    is_preferred: bool


class ItemDetail(ItemOut):
    balances: list[BalanceOut]
    policies: list[PolicyOut]
    conversions: list[ConversionOut]
    suppliers: list[SupplierOfferSummary]
    has_transactions: bool


# ── Warehouses ───────────────────────────────────────────────────────────────


class WarehouseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    address: str | None
    is_active: bool
    data_source: DataSource
    version: int
    created_at: datetime


class WarehouseCreate(BaseModel):
    code: str
    name: str = Field(min_length=1, max_length=255)
    address: str | None = Field(None, max_length=1000)

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        return normalize_code(v)


class WarehouseUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(None, min_length=1, max_length=255)
    address: str | None = Field(None, max_length=1000)
    is_active: bool | None = None


# ── Stock movements ──────────────────────────────────────────────────────────


class MovementType(enum.StrEnum):
    """What a user can post directly. Purchase receipts go through goods receipts."""

    ISSUE = "issue"
    TRANSFER = "transfer"
    ADJUSTMENT_IN = "adjustment_in"
    ADJUSTMENT_OUT = "adjustment_out"
    SCRAP = "scrap"
    OPENING_BALANCE = "opening_balance"
    PRODUCTION_CONSUMPTION = "production_consumption"
    PRODUCTION_OUTPUT = "production_output"


class Reference(BaseModel):
    type: Literal["production_order", "sales", "other"]
    id: uuid.UUID | None = None


class MovementIn(BaseModel):
    type: MovementType
    item_id: uuid.UUID
    warehouse_id: uuid.UUID
    to_warehouse_id: uuid.UUID | None = None
    quantity: PositiveQuantity
    uom_id: uuid.UUID | None = Field(None, description="Unit of `quantity`; default: base unit.")
    reference: Reference | None = None
    reason_code: ReasonCode | None = None
    occurred_at: datetime | None = None
    notes: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def _rules(self) -> MovementIn:
        if self.type == MovementType.TRANSFER:
            if self.to_warehouse_id is None:
                raise ValueError("A transfer needs to_warehouse_id.")
            if self.to_warehouse_id == self.warehouse_id:
                raise ValueError("A transfer needs two different warehouses.")
        elif self.to_warehouse_id is not None:
            raise ValueError("to_warehouse_id is only used by transfers.")
        if self.type in (MovementType.ADJUSTMENT_IN, MovementType.ADJUSTMENT_OUT):
            if self.reason_code is None or self.reason_code == ReasonCode.REVERSAL:
                raise ValueError(
                    "Adjustments need a reason_code: count_correction, damage, expiry, found "
                    "or other."
                )
        if self.type in (MovementType.PRODUCTION_CONSUMPTION, MovementType.PRODUCTION_OUTPUT):
            if (
                self.reference is None
                or self.reference.type != "production_order"
                or self.reference.id is None
            ):
                raise ValueError("Production postings need reference {type: production_order, id}.")
        return self


class TransactionOut(BaseModel):
    id: uuid.UUID
    txn_type: TxnType
    direction: int
    quantity: Quantity
    balance_after: Quantity
    unit_cost: UnitPrice | None
    item: ItemRef
    warehouse: WarehouseRef
    reference_type: str | None
    reference_id: uuid.UUID | None
    transfer_group_id: uuid.UUID | None
    reversal_of_id: uuid.UUID | None
    reversed_by_id: uuid.UUID | None = None
    reason_code: ReasonCode | None
    notes: str | None
    data_source: DataSource
    occurred_at: datetime
    posted_at: datetime
    created_by: uuid.UUID | None


class BalanceBrief(BaseModel):
    item_id: uuid.UUID
    warehouse_id: uuid.UUID
    on_hand: Quantity
    reserved: Quantity
    available: Quantity
    status: BalanceStatus


class PostingOut(BaseModel):
    transactions: list[TransactionOut]
    balances: list[BalanceBrief]


class ReverseIn(BaseModel):
    notes: str | None = Field(None, max_length=500)


# ── Dashboard ────────────────────────────────────────────────────────────────


class InventoryDashboard(BaseModel):
    sku_count: int
    warehouse_count: int
    stock_value: Money
    low_stock_count: int
    below_safety_count: int
    out_of_stock_count: int
    recent_movements: list[TransactionOut]


# ── CSV import ───────────────────────────────────────────────────────────────


class ImportRowError(BaseModel):
    row: int
    column: str | None
    message: str


class ImportResult(BaseModel):
    dry_run: bool
    rows: int
    items_created: int
    items_updated: int
    policies_set: int
    opening_balances: int
    errors: list[ImportRowError]
