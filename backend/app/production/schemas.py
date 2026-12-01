"""Production API schemas."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.dbtypes import DataSource
from app.core.types import Factor, Percent, PositiveQuantity, Quantity
from app.inventory.schemas import ItemRef, PostingOut, WarehouseRef, normalize_code
from app.production.models import ProductionStatus


def _working_days(value: list[int] | None) -> list[int] | None:
    if value is None:
        return None
    if not value or any(d < 1 or d > 7 for d in value) or len(set(value)) != len(value):
        raise ValueError("working_days must be distinct ISO weekdays 1–7 (1 = Monday).")
    return sorted(value)


# ── Lines and calendars ──────────────────────────────────────────────────────


class ProductionLineOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    capacity_units_per_day: Quantity
    working_days: list[int]
    is_active: bool
    data_source: DataSource
    version: int
    created_at: datetime


class ProductionLineCreate(BaseModel):
    code: str
    name: str = Field(min_length=1, max_length=255)
    capacity_units_per_day: PositiveQuantity
    working_days: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6])

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        return normalize_code(v)

    @field_validator("working_days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        return _working_days(v) or []


class ProductionLineUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(None, min_length=1, max_length=255)
    capacity_units_per_day: PositiveQuantity | None = None
    working_days: list[int] | None = None
    is_active: bool | None = None

    @field_validator("working_days")
    @classmethod
    def _days(cls, v: list[int] | None) -> list[int] | None:
        return _working_days(v)


class HolidayOut(BaseModel):
    id: uuid.UUID
    date: date
    name: str
    line_id: uuid.UUID | None


class HolidayCreate(BaseModel):
    date: date
    name: str = Field(min_length=1, max_length=100)
    line_id: uuid.UUID | None = Field(None, description="Omit for a factory-wide holiday.")


# ── BOMs ─────────────────────────────────────────────────────────────────────


class BomLineIn(BaseModel):
    component_item_id: uuid.UUID
    qty_per_output: PositiveQuantity
    scrap_pct: Percent = Decimal(0)
    notes: str | None = Field(None, max_length=255)


class BomCreate(BaseModel):
    item_id: uuid.UUID
    output_quantity: PositiveQuantity = Decimal(1)
    lines: list[BomLineIn] = Field(min_length=1, max_length=100)
    notes: str | None = Field(None, max_length=2000)
    activate: bool = True

    @model_validator(mode="after")
    def _unique_components(self) -> BomCreate:
        ids = [ln.component_item_id for ln in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("Each component may appear only once in a BOM.")
        return self


class BomLineOut(BaseModel):
    line_no: int
    component: ItemRef
    qty_per_output: Quantity
    scrap_pct: Percent
    qty_per_unit: Factor  # per one output unit, including scrap
    notes: str | None


class BomOut(BaseModel):
    id: uuid.UUID
    item: ItemRef
    version: int
    output_quantity: Quantity
    is_active: bool
    notes: str | None
    data_source: DataSource
    created_at: datetime
    lines: list[BomLineOut]


class BomSummary(BaseModel):
    id: uuid.UUID
    item: ItemRef
    version: int
    output_quantity: Quantity
    is_active: bool
    line_count: int
    data_source: DataSource
    created_at: datetime


# ── Production orders ────────────────────────────────────────────────────────


class ProductionOrderCreate(BaseModel):
    item_id: uuid.UUID
    line_id: uuid.UUID
    warehouse_id: uuid.UUID = Field(description="Where materials come from and output goes.")
    quantity: PositiveQuantity
    planned_start: date
    planned_end: date
    priority: int = Field(3, ge=1, le=5, description="1 = most urgent")
    notes: str | None = Field(None, max_length=2000)
    as_draft: bool = Field(False, description="Create as draft instead of planned.")

    @model_validator(mode="after")
    def _window(self) -> ProductionOrderCreate:
        if self.planned_end < self.planned_start:
            raise ValueError("planned_end can't be before planned_start.")
        return self


class ProductionOrderUpdate(BaseModel):
    version: int = Field(ge=1)
    quantity: PositiveQuantity | None = None
    line_id: uuid.UUID | None = None
    warehouse_id: uuid.UUID | None = None
    planned_start: date | None = None
    planned_end: date | None = None
    priority: int | None = Field(None, ge=1, le=5)
    notes: str | None = Field(None, max_length=2000)


class VersionComment(BaseModel):
    version: int = Field(ge=1)
    comment: str | None = Field(None, max_length=500)


class LineRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class MaterialOut(BaseModel):
    item: ItemRef
    qty_per_unit: Factor
    gross_qty: Quantity
    issued_qty: Quantity
    reserved_qty: Quantity
    still_needed: Quantity


class ProductionOrderOut(BaseModel):
    id: uuid.UUID
    number: str
    item: ItemRef
    bom_id: uuid.UUID | None
    bom_version: int | None
    line: LineRef
    warehouse: WarehouseRef
    quantity: Quantity
    quantity_completed: Quantity
    planned_start: date
    planned_end: date
    priority: int
    status: ProductionStatus
    notes: str | None
    released_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    data_source: DataSource
    version: int
    created_at: datetime
    updated_at: datetime
    materials: list[MaterialOut]
    allowed_actions: list[str]


class RequirementLine(BaseModel):
    item: ItemRef
    qty_per_unit: Factor
    gross_qty: Quantity
    issued_qty: Quantity
    still_needed: Quantity
    reserved_qty: Quantity
    on_hand: Quantity
    free_stock: Quantity  # on hand minus every order's reservations
    shortfall_now: Quantity
    scheduled_receipts: Quantity
    net_requirement: Quantity


class RequirementsOut(BaseModel):
    order_id: uuid.UUID
    number: str
    status: ProductionStatus
    bom_id: uuid.UUID | None
    bom_version: int | None
    warehouse: WarehouseRef
    remaining_quantity: Quantity
    receipts_counted_until: date
    can_start_now: bool
    fully_covered: bool
    lines: list[RequirementLine]
    notes: list[str]


class OutputIn(BaseModel):
    version: int | None = Field(None, ge=1, description="If given, must match the order.")
    quantity: PositiveQuantity
    backflush: bool = Field(True, description="Also consume components per the frozen BOM.")
    occurred_at: datetime | None = None
    notes: str | None = Field(None, max_length=500)


class ConsumeLine(BaseModel):
    item_id: uuid.UUID
    quantity: PositiveQuantity


class ConsumeIn(BaseModel):
    version: int | None = Field(None, ge=1)
    lines: list[ConsumeLine] = Field(min_length=1, max_length=100)
    occurred_at: datetime | None = None
    notes: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def _unique(self) -> ConsumeIn:
        ids = [ln.item_id for ln in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("List each component once.")
        return self


class ProductionPostingOut(BaseModel):
    order: ProductionOrderOut
    posting: PostingOut
