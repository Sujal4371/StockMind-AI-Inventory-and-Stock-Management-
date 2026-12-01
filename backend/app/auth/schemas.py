"""Auth, user and organisation-settings schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.permissions import UserRole

TokenDelivery = Literal["cookie", "body"]


class OrganizationIn(BaseModel):
    name: str = Field(min_length=2, max_length=255, examples=["Shree Textiles Pvt Ltd"])
    industry: str | None = Field(None, max_length=100, examples=["Textile manufacturing"])


class RegisterRequest(BaseModel):
    organization: OrganizationIn
    full_name: str = Field(min_length=2, max_length=255)
    email: EmailStr
    password: str = Field(max_length=128)
    token_delivery: TokenDelivery = "cookie"


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)
    token_delivery: TokenDelivery = Field(
        "cookie",
        description="'cookie' (browsers): httpOnly cookies, no tokens in the body. "
        "'body' (API clients, tests): tokens returned in the body, no cookies.",
    )


class RefreshRequest(BaseModel):
    refresh_token: str | None = Field(
        None, max_length=256, description="Body mode only. Browsers use the sm_refresh cookie."
    )


class LogoutRequest(BaseModel):
    refresh_token: str | None = Field(None, max_length=256)


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    token: str = Field(min_length=20, max_length=256)
    new_password: str = Field(max_length=128)


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    industry: str | None
    is_demo: bool


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    version: int


class UserDirectoryEntry(BaseModel):
    """Who's who in the organisation, so screens can show names instead of IDs. No emails."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    role: UserRole
    is_active: bool


class SessionOut(BaseModel):
    """Login/register/refresh result. Token fields are present only in body mode."""

    user: UserOut
    organization: OrganizationOut
    permissions: list[str]
    access_token: str | None = None
    refresh_token: str | None = None
    token_type: str | None = None
    expires_in: int


class MeOut(BaseModel):
    user: UserOut
    organization: OrganizationOut
    permissions: list[str]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=255)
    role: UserRole
    password: str = Field(max_length=128, description="Initial password; share it securely.")


class UserUpdate(BaseModel):
    version: int = Field(ge=1, description="Current version (optimistic concurrency).")
    full_name: str | None = Field(None, min_length=2, max_length=255)
    role: UserRole | None = None


class VersionIn(BaseModel):
    version: int = Field(ge=1)


# ── Organisation settings (Phase 1 §7.3) ──────────────────────────────────────


class OrgSettings(BaseModel):
    po_approval_threshold_inr: Decimal = Field(
        Decimal("500000.00"), ge=0, max_digits=14, decimal_places=2
    )
    over_receipt_tolerance_pct: Decimal = Field(
        Decimal("0.00"), ge=0, le=20, max_digits=5, decimal_places=2
    )
    allow_self_approval: bool = False
    working_days: list[int] = Field(
        default_factory=lambda: [1, 2, 3, 4, 5, 6], description="ISO weekdays, 1 = Monday"
    )
    timezone: str = "Asia/Kolkata"
    firm_fence_days: int = Field(14, ge=0, le=90)

    @field_validator("po_approval_threshold_inr", "over_receipt_tolerance_pct")
    @classmethod
    def _two_decimals(cls, value: Decimal) -> Decimal:
        return value.quantize(Decimal("0.01"))

    @field_validator("working_days")
    @classmethod
    def _valid_days(cls, value: list[int]) -> list[int]:
        if not value or any(d < 1 or d > 7 for d in value) or len(set(value)) != len(value):
            raise ValueError("working_days must be distinct ISO weekdays 1–7")
        return sorted(value)

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown IANA timezone") from exc
        return value


class OrgSettingsOut(BaseModel):
    settings: OrgSettings
    version: int


class OrgSettingsUpdate(BaseModel):
    version: int = Field(ge=1)
    po_approval_threshold_inr: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    over_receipt_tolerance_pct: Decimal | None = Field(
        None, ge=0, le=20, max_digits=5, decimal_places=2
    )
    allow_self_approval: bool | None = None
    working_days: list[int] | None = None
    timezone: str | None = None
    firm_fence_days: int | None = Field(None, ge=0, le=90)
