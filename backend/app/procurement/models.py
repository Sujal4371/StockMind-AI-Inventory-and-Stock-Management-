"""Procurement: suppliers, catalogue, price history, quotations, requisitions,
purchase orders, goods receipts and delivery records.

Prices are INR per item base unit (NUMERIC(18,4)); totals NUMERIC(18,2).
Purchase-order lines keep four quantities, all in the base unit:
  qty_received = qty_accepted + qty_rejected        (what physically arrived)
  open quantity = qty_ordered - qty_accepted - qty_cancelled
Only accepted quantity ever reaches stock.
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
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import (
    FACTOR,
    MONEY,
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


class POStatus(enum.StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    ORDERED = "ordered"
    PARTIALLY_RECEIVED = "partially_received"
    RECEIVED = "received"
    CANCELLED = "cancelled"


class RequisitionStatus(enum.StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    CONVERTED = "converted"
    CANCELLED = "cancelled"


class RequisitionSource(enum.StrEnum):
    MANUAL = "manual"
    ALERT = "alert"
    OPTIMIZER = "optimizer"
    AGENT = "agent"


class QuotationStatus(enum.StrEnum):
    RECEIVED = "received"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class PriceSource(enum.StrEnum):
    QUOTATION = "quotation"
    PURCHASE_ORDER = "purchase_order"
    CATALOGUE = "catalogue"


po_status_enum = pg_enum(POStatus, "po_status")
requisition_status_enum = pg_enum(RequisitionStatus, "requisition_status")
requisition_source_enum = pg_enum(RequisitionSource, "requisition_source")
quotation_status_enum = pg_enum(QuotationStatus, "quotation_status")
price_source_enum = pg_enum(PriceSource, "price_source")


class Supplier(Base):
    __tablename__ = "suppliers"
    __table_args__ = (UniqueConstraint("org_id", "id"), UniqueConstraint("org_id", "code"))

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(255))
    gstin: Mapped[str | None] = mapped_column(String(15))
    contact_name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32))
    address: Mapped[str | None] = mapped_column(Text)
    payment_terms_days: Mapped[int] = mapped_column(Integer, server_default="30", default=30)
    default_lead_time_days: Mapped[int] = mapped_column(Integer, server_default="7", default=7)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", default=True)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class SupplierItem(Base):
    """What a supplier sells: price per base unit, MOQ, order multiple, lead time, capacity."""

    __tablename__ = "supplier_items"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("supplier_id", "item_id"),
        ForeignKeyConstraint(["org_id", "supplier_id"], ["suppliers.org_id", "suppliers.id"]),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        Index(
            "uq_supplier_items_preferred",
            "org_id",
            "item_id",
            unique=True,
            postgresql_where=text("is_preferred"),
        ),
        Index(None, "org_id", "item_id"),
        CheckConstraint(
            "unit_price >= 0 AND moq_base >= 0 AND order_multiple_base > 0 "
            "AND lead_time_days >= 0 AND conversion_to_base > 0 "
            "AND (capacity_per_week_base IS NULL OR capacity_per_week_base > 0) "
            "AND (valid_to IS NULL OR valid_to >= valid_from)",
            name="valid_terms",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    supplier_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    supplier_sku: Mapped[str | None] = mapped_column(String(64))
    purchase_uom_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("uoms.id")
    )
    conversion_to_base: Mapped[Decimal] = mapped_column(
        FACTOR, server_default="1", default=Decimal(1)
    )
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    moq_base: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    order_multiple_base: Mapped[Decimal] = mapped_column(
        QTY, server_default="1", default=Decimal(1)
    )
    lead_time_days: Mapped[int] = mapped_column(Integer)
    capacity_per_week_base: Mapped[Decimal | None] = mapped_column(QTY)
    is_preferred: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    valid_from: Mapped[date] = mapped_column(Date, server_default=text("CURRENT_DATE"))
    valid_to: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", default=True)
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class SupplierPriceHistory(Base):
    __tablename__ = "supplier_price_history"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "supplier_id"], ["suppliers.org_id", "suppliers.id"]),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        Index(None, "org_id", "item_id", "effective_date"),
        CheckConstraint("unit_price >= 0", name="price_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    supplier_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    effective_date: Mapped[date] = mapped_column(Date)
    source: Mapped[PriceSource] = mapped_column(price_source_enum)
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()


class Quotation(Base):
    __tablename__ = "quotations"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "number"),
        ForeignKeyConstraint(["org_id", "supplier_id"], ["suppliers.org_id", "suppliers.id"]),
        Index(None, "org_id", "supplier_id", "quote_date"),
        CheckConstraint("valid_until >= quote_date", name="validity_after_quote_date"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    number: Mapped[str] = mapped_column(String(32))
    supplier_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    supplier_reference: Mapped[str | None] = mapped_column(String(64))
    quote_date: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date] = mapped_column(Date)
    status: Mapped[QuotationStatus] = mapped_column(
        quotation_status_enum,
        server_default=QuotationStatus.RECEIVED.value,
        default=QuotationStatus.RECEIVED,
    )
    notes: Mapped[str | None] = mapped_column(Text)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class QuotationLine(Base):
    __tablename__ = "quotation_lines"
    __table_args__ = (
        UniqueConstraint("quotation_id", "line_no"),
        ForeignKeyConstraint(
            ["org_id", "quotation_id"], ["quotations.org_id", "quotations.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        Index(None, "org_id", "item_id"),
        CheckConstraint(
            "quantity > 0 AND unit_price >= 0 AND unit_price_base >= 0 AND uom_factor > 0 "
            "AND (lead_time_days IS NULL OR lead_time_days >= 0) "
            "AND (moq_base IS NULL OR moq_base >= 0)",
            name="valid_terms",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    quotation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    quantity: Mapped[Decimal] = mapped_column(QTY)  # in the quoted unit
    uom_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("uoms.id"))
    uom_factor: Mapped[Decimal] = mapped_column(FACTOR)  # base units per quoted unit
    unit_price: Mapped[Decimal] = mapped_column(PRICE)  # per quoted unit
    unit_price_base: Mapped[Decimal] = mapped_column(PRICE)  # per base unit (comparable)
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    moq_base: Mapped[Decimal | None] = mapped_column(QTY)


class PurchaseRequisition(Base):
    __tablename__ = "purchase_requisitions"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "number"),
        Index(None, "org_id", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    number: Mapped[str] = mapped_column(String(32))
    source: Mapped[RequisitionSource] = mapped_column(
        requisition_source_enum,
        server_default=RequisitionSource.MANUAL.value,
        default=RequisitionSource.MANUAL,
    )
    source_ref: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[RequisitionStatus] = mapped_column(
        requisition_status_enum,
        server_default=RequisitionStatus.DRAFT.value,
        default=RequisitionStatus.DRAFT,
    )
    needed_by: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_comment: Mapped[str | None] = mapped_column(String(500))
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class PurchaseRequisitionLine(Base):
    __tablename__ = "purchase_requisition_lines"
    __table_args__ = (
        UniqueConstraint("requisition_id", "line_no"),
        ForeignKeyConstraint(
            ["org_id", "requisition_id"],
            ["purchase_requisitions.org_id", "purchase_requisitions.id"],
            ondelete="CASCADE",
            name="fk_pr_lines_requisition",
        ),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(
            ["org_id", "suggested_supplier_id"],
            ["suppliers.org_id", "suppliers.id"],
            name="fk_pr_lines_suggested_supplier",
        ),
        CheckConstraint(
            "quantity > 0 AND (suggested_unit_price IS NULL OR suggested_unit_price >= 0)",
            name="valid_line",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    requisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    quantity: Mapped[Decimal] = mapped_column(QTY)  # base unit
    suggested_supplier_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    suggested_unit_price: Mapped[Decimal | None] = mapped_column(PRICE)
    po_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # set on conversion
    notes: Mapped[str | None] = mapped_column(String(500))


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "po_number"),
        ForeignKeyConstraint(["org_id", "supplier_id"], ["suppliers.org_id", "suppliers.id"]),
        ForeignKeyConstraint(
            ["org_id", "requisition_id"],
            ["purchase_requisitions.org_id", "purchase_requisitions.id"],
        ),
        Index(None, "org_id", "status"),
        Index(None, "org_id", "supplier_id", "created_at"),
        CheckConstraint("total_amount >= 0", name="total_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    po_number: Mapped[str] = mapped_column(String(32))
    supplier_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    requisition_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[POStatus] = mapped_column(
        po_status_enum, server_default=POStatus.DRAFT.value, default=POStatus.DRAFT
    )
    order_date: Mapped[date | None] = mapped_column(Date)
    expected_date: Mapped[date] = mapped_column(Date)  # default for lines; "required by"
    total_amount: Mapped[Decimal] = mapped_column(MONEY, server_default="0", default=Decimal(0))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_comment: Mapped[str | None] = mapped_column(String(500))
    ordered_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(String(500))
    short_closed: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    version: Mapped[int] = mapped_column(Integer, server_default="1", default=1)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("po_id", "line_no"),
        ForeignKeyConstraint(["org_id", "po_id"], ["purchase_orders.org_id", "purchase_orders.id"]),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        Index(None, "org_id", "item_id", "expected_date"),
        CheckConstraint(
            "qty_ordered > 0 AND qty_accepted >= 0 AND qty_rejected >= 0 AND qty_cancelled >= 0 "
            "AND qty_received = qty_accepted + qty_rejected "
            "AND qty_cancelled <= qty_ordered AND unit_price >= 0",
            name="valid_quantities",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    qty_ordered: Mapped[Decimal] = mapped_column(QTY)
    qty_received: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    qty_accepted: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    qty_rejected: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    qty_cancelled: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    promised_date: Mapped[date | None] = mapped_column(Date)  # fixed when ordered
    expected_date: Mapped[date] = mapped_column(Date)  # revisable


class POStatusHistory(Base):
    """Append-only record of every PO status change."""

    __tablename__ = "po_status_history"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "po_id"], ["purchase_orders.org_id", "purchase_orders.id"]),
        Index(None, "org_id", "po_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    from_status: Mapped[POStatus | None] = mapped_column(po_status_enum)
    to_status: Mapped[POStatus] = mapped_column(po_status_enum)
    changed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    comment: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = created_at_col()


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "grn_number"),
        ForeignKeyConstraint(["org_id", "po_id"], ["purchase_orders.org_id", "purchase_orders.id"]),
        Index(None, "org_id", "receipt_date"),
        Index(None, "org_id", "po_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    grn_number: Mapped[str] = mapped_column(String(32))
    po_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    receipt_date: Mapped[date] = mapped_column(Date)
    delivery_note_ref: Mapped[str | None] = mapped_column(String(64))
    notes: Mapped[str | None] = mapped_column(Text)
    received_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    data_source: Mapped[DataSource] = mapped_column(
        data_source_enum, server_default=DataSource.MANUAL.value, default=DataSource.MANUAL
    )
    created_at: Mapped[datetime] = created_at_col()


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "grn_id"], ["goods_receipts.org_id", "goods_receipts.id"]),
        ForeignKeyConstraint(
            ["org_id", "po_line_id"], ["purchase_order_lines.org_id", "purchase_order_lines.id"]
        ),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        ForeignKeyConstraint(
            ["org_id", "stock_transaction_id"],
            ["stock_transactions.org_id", "stock_transactions.id"],
            name="fk_grn_lines_stock_transaction",
        ),
        Index(None, "org_id", "po_line_id"),
        CheckConstraint(
            "qty_received > 0 AND qty_accepted >= 0 AND qty_rejected >= 0 "
            "AND qty_received = qty_accepted + qty_rejected",
            name="valid_quantities",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    grn_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    po_line_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    qty_received: Mapped[Decimal] = mapped_column(QTY)
    qty_accepted: Mapped[Decimal] = mapped_column(QTY)
    qty_rejected: Mapped[Decimal] = mapped_column(QTY)
    rejection_reason: Mapped[str | None] = mapped_column(String(255))
    stock_transaction_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class SupplierDelivery(Base):
    """One row per PO line: promised vs actual delivery, for reliability metrics."""

    __tablename__ = "supplier_deliveries"
    __table_args__ = (
        UniqueConstraint("po_line_id"),
        ForeignKeyConstraint(["org_id", "supplier_id"], ["suppliers.org_id", "suppliers.id"]),
        ForeignKeyConstraint(
            ["org_id", "po_line_id"], ["purchase_order_lines.org_id", "purchase_order_lines.id"]
        ),
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        Index(None, "org_id", "supplier_id", "first_receipt_date"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    supplier_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    po_line_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    promised_date: Mapped[date] = mapped_column(Date)
    first_receipt_date: Mapped[date | None] = mapped_column(Date)
    completed_date: Mapped[date | None] = mapped_column(Date)
    lateness_days: Mapped[int | None] = mapped_column(Integer)  # first receipt − promised
    qty_ordered: Mapped[Decimal] = mapped_column(QTY)
    qty_accepted: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    qty_rejected: Mapped[Decimal] = mapped_column(QTY, server_default="0", default=Decimal(0))
    closed: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    updated_at: Mapped[datetime] = updated_at_col()
