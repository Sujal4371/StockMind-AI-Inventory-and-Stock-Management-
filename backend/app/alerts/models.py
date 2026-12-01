"""Alerts raised by validated business rules (Phase 1 FR-AN-02, AN-01).

Every alert stores the rule that fired, the inputs and values it saw, and a link to the
record that triggered it, so it can always be traced back to an actual calculation.
At most one unresolved alert exists per dedupe_key (e.g. LOW_STOCK:<item>:<warehouse>).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import created_at_col, org_fk, pg_enum, updated_at_col, uuid_pk
from app.database import Base


class AlertRule(enum.StrEnum):
    LOW_STOCK = "LOW_STOCK"  # available <= reorder level
    BELOW_SAFETY = "BELOW_SAFETY"  # on hand < safety stock
    PO_OVERDUE = "PO_OVERDUE"  # an open PO line is past its expected date


class AlertSeverity(enum.StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AlertStatus(enum.StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


alert_rule_enum = pg_enum(AlertRule, "alert_rule")
alert_severity_enum = pg_enum(AlertSeverity, "alert_severity")
alert_status_enum = pg_enum(AlertStatus, "alert_status")


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "item_id"], ["items.org_id", "items.id"]),
        ForeignKeyConstraint(["org_id", "warehouse_id"], ["warehouses.org_id", "warehouses.id"]),
        Index(
            "uq_alerts_unresolved_dedupe",
            "org_id",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status <> 'resolved'"),
        ),
        Index(None, "org_id", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    org_id: Mapped[uuid.UUID] = org_fk()
    rule: Mapped[AlertRule] = mapped_column(alert_rule_enum)
    severity: Mapped[AlertSeverity] = mapped_column(alert_severity_enum)
    status: Mapped[AlertStatus] = mapped_column(
        alert_status_enum, server_default=AlertStatus.OPEN.value, default=AlertStatus.OPEN
    )
    dedupe_key: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(255))
    item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    warehouse_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ref_type: Mapped[str | None] = mapped_column(String(32))
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
