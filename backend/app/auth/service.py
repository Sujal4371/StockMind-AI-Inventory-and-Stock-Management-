"""Authentication: registration, login, refresh rotation, logout, password reset."""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Organization, PasswordResetToken, RefreshToken, User
from app.auth.schemas import RegisterRequest
from app.config import settings
from app.core.context import get_context
from app.core.errors import AppError
from app.core.permissions import UserRole
from app.core.ratelimit import account_key, hit, raise_if_limited
from app.core.security import (
    burn_password_check,
    create_access_token,
    enforce_password_policy,
    hash_password,
    hash_token,
    new_csrf_token,
    new_opaque_token,
    verify_password,
)
from app.database import set_tenant
from app.platform.audit import record_audit
from app.platform.models import OutboxMessage, OutboxStatus

logger = logging.getLogger("stockmind.auth")


@dataclass
class IssuedSession:
    user: User
    access_token: str
    access_ttl: int
    refresh_token: str
    refresh_token_id: uuid.UUID
    csrf_token: str


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "org"
    return f"{base}-{secrets.token_hex(3)}"


def _now() -> datetime:
    return datetime.now(UTC)


async def _issue_session(
    db: AsyncSession, user: User, family_id: uuid.UUID | None = None
) -> IssuedSession:
    ctx = get_context()
    refresh_plain = new_opaque_token()
    family = family_id or uuid.uuid4()
    token_id = uuid.uuid4()
    db.add(
        RefreshToken(
            id=token_id,
            user_id=user.id,
            org_id=user.org_id,
            family_id=family,
            token_hash=hash_token(refresh_plain),
            expires_at=_now() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            ip=ctx.get("client_ip"),
            user_agent=(ctx.get("user_agent") or "")[:255] or None,
        )
    )
    access, ttl = create_access_token(user.id, user.org_id, user.role.value, family)
    return IssuedSession(user, access, ttl, refresh_plain, token_id, new_csrf_token())


async def revoke_user_sessions(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def register(db: AsyncSession, data: RegisterRequest) -> IssuedSession:
    email = normalize_email(data.email)
    enforce_password_policy(data.password, email)
    if (await db.execute(select(User.id).where(User.email == email))).first():
        raise AppError(409, "EMAIL_EXISTS", "An account with this email already exists.")

    org = Organization(
        name=data.organization.name.strip(),
        slug=_slugify(data.organization.name),
        industry=data.organization.industry,
        settings={},
    )
    db.add(org)
    await db.flush()
    await set_tenant(db, org.id)

    user = User(
        org_id=org.id,
        email=email,
        password_hash=hash_password(data.password),
        full_name=data.full_name.strip(),
        role=UserRole.ADMIN,
        password_changed_at=_now(),
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:  # concurrent registration with the same email
        await db.rollback()
        raise AppError(409, "EMAIL_EXISTS", "An account with this email already exists.") from exc

    session = await _issue_session(db, user)
    await record_audit(
        db,
        org_id=org.id,
        user_id=user.id,
        action="auth.register",
        entity_type="organization",
        entity_id=org.id,
        after={"organization": org.name, "admin_email": email},
    )
    user.last_login_at = _now()
    await db.commit()
    await db.refresh(user)
    return session


async def login(db: AsyncSession, email: str, password: str) -> IssuedSession:
    email = normalize_email(email)
    raise_if_limited(
        await hit(
            "login-acct",
            account_key(email),
            settings.RATE_LIMIT_LOGIN_PER_ACCOUNT,
            settings.LOGIN_ACCOUNT_WINDOW_SECONDS,
        )
    )

    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        burn_password_check(password)
        raise AppError(401, "INVALID_CREDENTIALS", "Incorrect email or password.")

    valid, upgraded_hash = verify_password(password, user.password_hash)
    await set_tenant(db, user.org_id)
    if not valid:
        await record_audit(
            db,
            org_id=user.org_id,
            user_id=user.id,
            action="auth.login_failed",
            entity_type="user",
            entity_id=user.id,
        )
        await db.commit()
        raise AppError(401, "INVALID_CREDENTIALS", "Incorrect email or password.")
    if not user.is_active or not user.organization.is_active:
        raise AppError(403, "ACCOUNT_INACTIVE", "This account is deactivated.")

    if upgraded_hash:
        user.password_hash = upgraded_hash
    user.last_login_at = _now()
    session = await _issue_session(db, user)
    await record_audit(
        db,
        org_id=user.org_id,
        user_id=user.id,
        action="auth.login",
        entity_type="user",
        entity_id=user.id,
    )
    await db.commit()
    return session


async def refresh(db: AsyncSession, refresh_plain: str) -> IssuedSession:
    token = (
        await db.execute(
            select(RefreshToken)
            .where(RefreshToken.token_hash == hash_token(refresh_plain))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if token is None:
        raise AppError(401, "INVALID_TOKEN", "Invalid refresh token.")

    if token.revoked_at is not None:
        # A rotated (or revoked) token was presented again: assume theft, kill the family.
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == token.family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=_now())
        )
        await set_tenant(db, token.org_id)
        await record_audit(
            db,
            org_id=token.org_id,
            user_id=token.user_id,
            action="auth.refresh_reuse_detected",
            entity_type="session",
            entity_id=token.family_id,
            actor_type="system",
        )
        await db.commit()
        raise AppError(401, "TOKEN_REUSED", "Session revoked. Please sign in again.")

    if token.expires_at <= _now():
        raise AppError(401, "TOKEN_EXPIRED", "Session expired. Please sign in again.")

    user = await db.get(User, token.user_id)
    if user is None or not user.is_active:
        raise AppError(401, "INVALID_TOKEN", "Session is no longer valid.")

    session = await _issue_session(db, user, family_id=token.family_id)
    token.revoked_at = _now()
    token.replaced_by_id = session.refresh_token_id
    await db.commit()
    return session


async def logout(db: AsyncSession, refresh_plain: str | None) -> None:
    if not refresh_plain:
        return
    token = (
        await db.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(refresh_plain))
        )
    ).scalar_one_or_none()
    if token is None:
        return
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == token.family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    await set_tenant(db, token.org_id)
    await record_audit(
        db,
        org_id=token.org_id,
        user_id=token.user_id,
        action="auth.logout",
        entity_type="session",
        entity_id=token.family_id,
    )
    await db.commit()


async def request_password_reset(db: AsyncSession, email: str) -> None:
    """Always succeeds from the caller's view (no account enumeration).

    No email is sent: this project has no mail integration (master prompt rule 16).
    In development/test the reset link is written to the server log instead.
    """
    email = normalize_email(email)
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None or not user.is_active:
        burn_password_check("x" * 12)
        return

    token_plain = new_opaque_token()
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(token_plain),
            expires_at=_now() + timedelta(minutes=settings.PASSWORD_RESET_EXPIRE_MINUTES),
            ip=get_context().get("client_ip"),
        )
    )
    await set_tenant(db, user.org_id)
    db.add(
        OutboxMessage(
            org_id=user.org_id,
            channel="email",
            to_address=email,
            subject="Reset your StockMind password",
            template="password_reset",
            status=OutboxStatus.SUPPRESSED,
        )
    )
    await record_audit(
        db,
        org_id=user.org_id,
        user_id=user.id,
        action="auth.password_reset_requested",
        entity_type="user",
        entity_id=user.id,
    )
    await db.commit()

    if settings.is_dev_like:
        logger.info(
            "DEV ONLY: password reset link for %s: %s/reset-password?token=%s",
            email,
            settings.FRONTEND_URL,
            token_plain,
        )
    else:
        logger.info("Password reset requested; no mail integration configured, nothing sent.")


async def confirm_password_reset(db: AsyncSession, token_plain: str, new_password: str) -> None:
    row = (
        await db.execute(
            select(PasswordResetToken)
            .where(PasswordResetToken.token_hash == hash_token(token_plain))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.used_at is not None or row.expires_at <= _now():
        raise AppError(400, "INVALID_RESET_TOKEN", "This reset link is invalid or has expired.")
    user = await db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise AppError(400, "INVALID_RESET_TOKEN", "This reset link is invalid or has expired.")

    enforce_password_policy(new_password, user.email)
    user.password_hash = hash_password(new_password)
    user.password_changed_at = _now()
    row.used_at = _now()
    # Any other reset links sent to this user stop working too.
    await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .values(used_at=_now())
    )
    await revoke_user_sessions(db, user.id)
    await set_tenant(db, user.org_id)
    await record_audit(
        db,
        org_id=user.org_id,
        user_id=user.id,
        action="auth.password_reset",
        entity_type="user",
        entity_id=user.id,
    )
    await db.commit()
