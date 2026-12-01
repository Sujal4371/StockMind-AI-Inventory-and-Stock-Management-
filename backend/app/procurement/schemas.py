"""Procurement API schemas. Quantities are in the item's base unit unless a `uom_id` says
otherwise; prices are INR per base unit; money totals have 2 decimals."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, PlainSerializer, field_validator, model_validator

from app.core.dbtypes import DataSource
from app.core.types import (
    Factor,
    Money,
    NonNegativeQuantity,
    PositiveQuantity,
    Quantity,
    UnitPrice,
)
from app.inventory.schemas import ItemRef, UomRef, WarehouseRef, normalize_code
from app.procurement.models import (
    POStatus,
    PriceSource,
    QuotationStatus,
    RequisitionSource,
    RequisitionStatus,
)

GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

# A share between 0 and 1, sent as a 4-decimal string ("0.8333").
Ratio = Annotated[
    Decimal | None,
    PlainSerializer(lambda v: None if v is None else f"{v:.4f}", when_used="json"),
]


class SupplierRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


# ── Suppliers ────────────────────────────────────────────────────────────────


class SupplierOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    gstin: str | None
    contact_name: str | None
    email: str | None
    phone: str | None
    address: str | None
    payment_terms_days: int
    default_lead_time_days: int
    notes: str | None
    is_active: bool
    data_source: DataSource
    version: int
    created_at: datetime
    updated_at: datetime
    item_count: int = 0


class _SupplierFields(BaseModel):
    gstin: str | None = Field(None, description="15-character Indian GST number")
    contact_name: str | None = Field(None, max_length=255)
    email: EmailStr | None = None
    phone: str | None = Field(None, pattern=r"^[0-9+()\- ]{6,32}$")
    address: str | None = Field(None, max_length=1000)
    payment_terms_days: int | None = Field(None, ge=0, le=365)
    default_lead_time_days: int | None = Field(None, ge=0, le=365)
    notes: str | None = Field(None, max_length=2000)

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.strip().upper()
        if not GSTIN_PATTERN.match(v):
            raise ValueError("Not a valid GSTIN (e.g. 27AAPFU0939F1ZV).")
        return v


class SupplierCreate(_SupplierFields):
    code: str
    name: str = Field(min_length=1, max_length=255)

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        return normalize_code(v)


class SupplierUpdate(_SupplierFields):
    version: int = Field(ge=1)
    name: str | None = Field(None, min_length=1, max_length=255)
    is_active: bool | None = None


class SupplierItemOut(BaseModel):
    supplier: SupplierRef
    item: ItemRef
    supplier_sku: str | None
    purchase_uom: UomRef | None
    conversion_to_base: Factor
    unit_price: UnitPrice
    moq_base: NonNegativeQuantity
    order_multiple_base: PositiveQuantity
    lead_time_days: int
    capacity_per_week_base: PositiveQuantity | None
    is_preferred: bool
    valid_from: date
    valid_to: date | None
    is_active: bool
    version: int
    updated_at: datetime


class SupplierItemIn(BaseModel):
    version: int | None = Field(None, ge=1, description="Required when changing an existing row.")
    supplier_sku: str | None = Field(None, max_length=64)
    purchase_uom_id: uuid.UUID | None = None
    conversion_to_base: Factor = Field(Decimal(1), description="Base units per purchase unit.")
    unit_price: UnitPrice = Field(description="INR per base unit.")
    moq_base: NonNegativeQuantity = Decimal(0)
    order_multiple_base: PositiveQuantity = Decimal(1)
    lead_time_days: int = Field(ge=0, le=365)
    capacity_per_week_base: PositiveQuantity | None = None
    is_preferred: bool = False
    valid_from: date | None = None
    valid_to: date | None = None
    is_active: bool = True

    @model_validator(mode="after")
    def _validity(self) -> SupplierItemIn:
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to can't be before valid_from.")
        return self


class SupplierPerformance(BaseModel):
    supplier_id: uuid.UUID
    window_days: int
    window_start: date
    deliveries: int
    min_deliveries: int
    sufficient_data: bool
    on_time_rate: Ratio
    median_lateness_days: Ratio
    p90_lateness_days: Ratio
    fill_rate: Ratio
    rejected_share: Ratio
    open_lines: int
    notes: list[str]


class PriceHistoryOut(BaseModel):
    supplier: SupplierRef
    unit_price: UnitPrice
    effective_date: date
    source: PriceSource
    source_id: uuid.UUID | None
    created_at: datetime


# ── Quotations ───────────────────────────────────────────────────────────────


class QuotationLineIn(BaseModel):
    item_id: uuid.UUID
    quantity: PositiveQuantity
    uom_id: uuid.UUID | None = Field(None, description="Quoted unit; default the base unit.")
    unit_price: UnitPrice = Field(description="INR per quoted unit.")
    lead_time_days: int | None = Field(None, ge=0, le=365)
    moq_base: NonNegativeQuantity | None = None


class QuotationCreate(BaseModel):
    supplier_id: uuid.UUID
    supplier_reference: str | None = Field(None, max_length=64)
    quote_date: date
    valid_until: date
    notes: str | None = Field(None, max_length=2000)
    lines: list[QuotationLineIn] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _dates(self) -> QuotationCreate:
        if self.valid_until < self.quote_date:
            raise ValueError("valid_until can't be before quote_date.")
        return self


class QuotationUpdate(BaseModel):
    version: int = Field(ge=1)
    supplier_reference: str | None = Field(None, max_length=64)
    valid_until: date | None = None
    notes: str | None = Field(None, max_length=2000)


class QuotationLineOut(BaseModel):
    line_no: int
    item: ItemRef
    quantity: Quantity
    uom: UomRef
    uom_factor: Factor
    unit_price: UnitPrice
    unit_price_base: UnitPrice
    quantity_base: Quantity
    line_amount: Money
    lead_time_days: int | None
    moq_base: Quantity | None


class QuotationOut(BaseModel):
    id: uuid.UUID
    number: str
    supplier: SupplierRef
    supplier_reference: str | None
    quote_date: date
    valid_until: date
    status: QuotationStatus
    is_expired: bool
    notes: str | None
    data_source: DataSource
    version: int
    created_at: datetime
    total_amount: Money
    lines: list[QuotationLineOut]


class AcceptQuotationIn(BaseModel):
    version: int = Field(ge=1)
    update_catalogue: bool = Field(
        False, description="Also set the supplier's catalogue price, lead time and MOQ."
    )


class RejectQuotationIn(BaseModel):
    version: int = Field(ge=1)
    comment: str | None = Field(None, max_length=500)


class QuoteComparisonRow(BaseModel):
    quotation_id: uuid.UUID
    number: str
    supplier: SupplierRef
    quote_date: date
    valid_until: date
    status: QuotationStatus
    is_expired: bool
    quantity_base: Quantity
    unit_price_base: UnitPrice
    lead_time_days: int | None
    moq_base: Quantity | None
    rank: int | None
    is_best: bool
    difference_vs_best_pct: Money | None


class QuoteComparison(BaseModel):
    item: ItemRef
    compared_on: date
    best_quotation_id: uuid.UUID | None
    rows: list[QuoteComparisonRow]
    notes: list[str]


# ── Requisitions ─────────────────────────────────────────────────────────────


class RequisitionLineIn(BaseModel):
    item_id: uuid.UUID
    quantity: PositiveQuantity
    suggested_supplier_id: uuid.UUID | None = None
    suggested_unit_price: UnitPrice | None = None
    notes: str | None = Field(None, max_length=500)


class RequisitionCreate(BaseModel):
    source: Literal[RequisitionSource.MANUAL, RequisitionSource.ALERT] = RequisitionSource.MANUAL
    source_ref: str | None = Field(None, max_length=64, description="e.g. the alert id")
    needed_by: date | None = None
    notes: str | None = Field(None, max_length=2000)
    lines: list[RequisitionLineIn] = Field(min_length=1, max_length=100)


class RequisitionUpdate(BaseModel):
    version: int = Field(ge=1)
    needed_by: date | None = None
    notes: str | None = Field(None, max_length=2000)
    lines: list[RequisitionLineIn] | None = Field(None, min_length=1, max_length=100)


class RequisitionLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item: ItemRef
    quantity: Quantity
    suggested_supplier: SupplierRef | None
    suggested_unit_price: UnitPrice | None
    po_id: uuid.UUID | None
    notes: str | None


class RequisitionOut(BaseModel):
    id: uuid.UUID
    number: str
    source: RequisitionSource
    source_ref: str | None
    status: RequisitionStatus
    needed_by: date | None
    notes: str | None
    requested_by: uuid.UUID
    submitted_at: datetime | None
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    decision_comment: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    lines: list[RequisitionLineOut]
    po_ids: list[uuid.UUID]
    allowed_actions: list[str]


class DecisionIn(BaseModel):
    version: int = Field(ge=1)
    comment: str | None = Field(None, max_length=500)


class ConvertIn(BaseModel):
    version: int = Field(ge=1)
    supplier_overrides: dict[uuid.UUID, uuid.UUID] = Field(
        default_factory=dict, description="Requisition line id → supplier id."
    )
    expected_date: date | None = None


# ── Purchase orders ──────────────────────────────────────────────────────────


class POLineIn(BaseModel):
    item_id: uuid.UUID
    quantity: PositiveQuantity
    unit_price: UnitPrice | None = Field(
        None, description="INR per base unit; default: the supplier's catalogue price."
    )
    expected_date: date | None = None


def _unique_items(lines: list[POLineIn]) -> None:
    ids = [ln.item_id for ln in lines]
    if len(ids) != len(set(ids)):
        raise ValueError("List each item once per purchase order.")


class POCreate(BaseModel):
    supplier_id: uuid.UUID
    expected_date: date
    notes: str | None = Field(None, max_length=2000)
    lines: list[POLineIn] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _lines(self) -> POCreate:
        _unique_items(self.lines)
        return self


class POUpdate(BaseModel):
    version: int = Field(ge=1)
    expected_date: date | None = None
    notes: str | None = Field(None, max_length=2000)
    lines: list[POLineIn] | None = Field(None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _lines(self) -> POUpdate:
        if self.lines:
            _unique_items(self.lines)
        return self


class POLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item: ItemRef
    qty_ordered: Quantity
    qty_received: Quantity
    qty_accepted: Quantity
    qty_rejected: Quantity
    qty_cancelled: Quantity
    qty_open: Quantity
    unit_price: UnitPrice
    line_amount: Money
    promised_date: date | None
    expected_date: date


class ApprovalInfo(BaseModel):
    threshold: Money
    requires_high_value_approval: bool
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    comment: str | None


class POSummary(BaseModel):
    id: uuid.UUID
    po_number: str
    supplier: SupplierRef
    status: POStatus
    order_date: date | None
    expected_date: date
    total_amount: Money
    line_count: int
    is_overdue: bool
    data_source: DataSource
    created_at: datetime
    updated_at: datetime


class POOut(BaseModel):
    id: uuid.UUID
    po_number: str
    supplier: SupplierRef
    requisition_id: uuid.UUID | None
    status: POStatus
    order_date: date | None
    expected_date: date
    total_amount: Money
    notes: str | None
    created_by: uuid.UUID
    submitted_at: datetime | None
    ordered_by: uuid.UUID | None
    ordered_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    short_closed: bool
    is_overdue: bool
    data_source: DataSource
    version: int
    created_at: datetime
    updated_at: datetime
    approval: ApprovalInfo
    lines: list[POLineOut]
    allowed_actions: list[str]


class TransitionIn(BaseModel):
    version: int = Field(ge=1)
    comment: str | None = Field(None, max_length=500)


class ExpectedDateIn(BaseModel):
    version: int = Field(ge=1, description="The purchase order's version.")
    expected_date: date
    comment: str | None = Field(None, max_length=500)


class StatusHistoryOut(BaseModel):
    from_status: POStatus | None
    to_status: POStatus
    changed_by: uuid.UUID | None
    comment: str | None
    created_at: datetime


# ── Goods receipts ───────────────────────────────────────────────────────────


class ReceiptLineIn(BaseModel):
    po_line_id: uuid.UUID
    qty_received: PositiveQuantity
    qty_accepted: NonNegativeQuantity
    qty_rejected: NonNegativeQuantity = Decimal(0)
    rejection_reason: str | None = Field(None, max_length=255)

    @model_validator(mode="after")
    def _split(self) -> ReceiptLineIn:
        if self.qty_accepted + self.qty_rejected != self.qty_received:
            raise ValueError("qty_received must equal qty_accepted + qty_rejected.")
        if self.qty_rejected > 0 and not (self.rejection_reason or "").strip():
            raise ValueError("Say why goods were rejected (rejection_reason).")
        return self


class ReceiptIn(BaseModel):
    warehouse_id: uuid.UUID
    receipt_date: date | None = Field(None, description="Default: today (organisation time).")
    delivery_note_ref: str | None = Field(None, max_length=64)
    notes: str | None = Field(None, max_length=2000)
    lines: list[ReceiptLineIn] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _unique(self) -> ReceiptIn:
        ids = [ln.po_line_id for ln in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("List each purchase-order line once.")
        return self


class ReceiptLineOut(BaseModel):
    id: uuid.UUID
    po_line_id: uuid.UUID
    line_no: int
    item: ItemRef
    warehouse: WarehouseRef
    qty_received: Quantity
    qty_accepted: Quantity
    qty_rejected: Quantity
    rejection_reason: str | None
    stock_transaction_id: uuid.UUID | None


class ReceiptOut(BaseModel):
    id: uuid.UUID
    grn_number: str
    po_id: uuid.UUID
    po_number: str
    supplier: SupplierRef
    receipt_date: date
    delivery_note_ref: str | None
    notes: str | None
    received_by: uuid.UUID | None
    data_source: DataSource
    created_at: datetime
    lines: list[ReceiptLineOut]
