"""/api/v1/users: user administration (`users.manage`), plus a names-only directory that
every signed-in user can read (so audit trails and documents show who did what)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.schemas import UserCreate, UserDirectoryEntry, UserOut, UserUpdate, VersionIn
from app.auth.service import normalize_email, revoke_user_sessions
from app.core import idempotency
from app.core.deps import PageParams, Principal, get_principal, require_permission
from app.core.errors import AppError, not_found
from app.core.permissions import Permission, UserRole
from app.core.schemas import ErrorResponse, Page
from app.core.security import enforce_password_policy, hash_password
from app.database import get_db
from app.platform.audit import record_audit

router = APIRouter(prefix="/users", tags=["Users"])
_manage = require_permission(Permission.USERS_MANAGE)
_ERRORS = {code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409)}


def _snapshot(user: User) -> dict[str, Any]:
    return {
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role.value,
        "is_active": user.is_active,
    }


async def _get_user(db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> User:
    user = (
        await db.execute(select(User).where(User.id == user_id, User.org_id == org_id))
    ).scalar_one_or_none()
    if user is None:
        raise not_found("User")  # also for other tenants' users: no existence leak
    return user


def _check_version(user: User, version: int) -> None:
    if user.version != version:
        raise AppError(
            409,
            "VERSION_CONFLICT",
            "This user was changed by someone else. Reload and retry.",
            {"current_version": user.version},
        )


async def _other_active_admins(db: AsyncSession, org_id: uuid.UUID, exclude: uuid.UUID) -> int:
    return (
        await db.execute(
            select(func.count())
            .select_from(User)
            .where(
                User.org_id == org_id,
                User.role == UserRole.ADMIN,
                User.is_active.is_(True),
                User.id != exclude,
            )
        )
    ).scalar_one()


@router.get("", response_model=Page[UserOut], responses=_ERRORS, summary="List users")
async def list_users(
    page: PageParams = Depends(),
    q: str | None = Query(None, max_length=100, description="Search name or email"),
    role: UserRole | None = None,
    is_active: bool | None = None,
    principal: Principal = Depends(_manage),
    db: AsyncSession = Depends(get_db),
) -> Page[UserOut]:
    conditions = [User.org_id == principal.org_id]
    if q:
        pattern = f"%{q.strip().lower()}%"
        conditions.append(or_(User.email.like(pattern), func.lower(User.full_name).like(pattern)))
    if role:
        conditions.append(User.role == role)
    if is_active is not None:
        conditions.append(User.is_active.is_(is_active))
    total = (
        await db.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    rows = (
        (
            await db.execute(
                select(User)
                .where(*conditions)
                .order_by(User.full_name, User.id)
                .offset(page.offset)
                .limit(page.page_size)
            )
        )
        .scalars()
        .all()
    )
    return Page.build([UserOut.model_validate(u) for u in rows], total, page)


@router.post(
    "",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a user (supports Idempotency-Key)",
)
async def create_user(
    data: UserCreate,
    request: Request,
    principal: Principal = Depends(_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    claim = await idempotency.claim(
        db,
        request,
        org_id=principal.org_id,
        user_id=principal.user_id,
        body=data.model_dump(mode="json"),
    )
    if claim and claim.replay:
        return claim.replay

    email = normalize_email(data.email)
    enforce_password_policy(data.password, email)
    if (await db.execute(select(User.id).where(User.email == email))).first():
        raise AppError(409, "EMAIL_EXISTS", "An account with this email already exists.")

    user = User(
        org_id=principal.org_id,
        email=email,
        full_name=data.full_name.strip(),
        role=data.role,
        password_hash=hash_password(data.password),
        created_by=principal.user_id,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="user.create",
        entity_type="user",
        entity_id=user.id,
        after=_snapshot(user),
    )
    body = UserOut.model_validate(user).model_dump(mode="json")
    await idempotency.store_response(
        db, claim, org_id=principal.org_id, user_id=principal.user_id, status_code=201, body=body
    )
    await db.commit()
    return JSONResponse(body, status_code=201)


@router.get(
    "/directory",
    response_model=list[UserDirectoryEntry],
    responses=_ERRORS,
    summary="Names and roles of everyone in your organisation",
)
async def user_directory(
    principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
) -> list[UserDirectoryEntry]:
    # `users` has no row-level security (login reads it before a tenant is known), so the
    # organisation filter here is the isolation.
    rows = await db.execute(
        select(User).where(User.org_id == principal.org_id).order_by(User.full_name, User.id)
    )
    return [UserDirectoryEntry.model_validate(u) for u in rows.scalars()]


@router.get("/{user_id}", response_model=UserOut, responses=_ERRORS, summary="Get a user")
async def get_user(
    user_id: uuid.UUID, principal: Principal = Depends(_manage), db: AsyncSession = Depends(get_db)
) -> UserOut:
    return UserOut.model_validate(await _get_user(db, principal.org_id, user_id))


@router.patch(
    "/{user_id}", response_model=UserOut, responses=_ERRORS, summary="Update name or role"
)
async def update_user(
    user_id: uuid.UUID,
    data: UserUpdate,
    principal: Principal = Depends(_manage),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    user = await _get_user(db, principal.org_id, user_id)
    _check_version(user, data.version)
    before = _snapshot(user)
    if data.role is not None and data.role != user.role:
        if user.role == UserRole.ADMIN and not await _other_active_admins(db, user.org_id, user.id):
            raise AppError(
                409, "LAST_ADMIN", "The organisation must keep at least one active Admin."
            )
        user.role = data.role
        await revoke_user_sessions(db, user.id)  # new permissions take effect at next sign-in
    if data.full_name is not None:
        user.full_name = data.full_name.strip()
    if _snapshot(user) == before:
        return UserOut.model_validate(user)
    user.version += 1
    await record_audit(
        db,
        org_id=principal.org_id,
        user_id=principal.user_id,
        action="user.update",
        entity_type="user",
        entity_id=user.id,
        before=before,
        after=_snapshot(user),
    )
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post(
    "/{user_id}/deactivate",
    response_model=UserOut,
    responses=_ERRORS,
    summary="Deactivate a user and revoke their sessions",
)
async def deactivate_user(
    user_id: uuid.UUID,
    data: VersionIn,
    principal: Principal = Depends(_manage),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    user = await _get_user(db, principal.org_id, user_id)
    _check_version(user, data.version)
    if user.id == principal.user_id:
        raise AppError(409, "CANNOT_DEACTIVATE_SELF", "You cannot deactivate your own account.")
    if user.role == UserRole.ADMIN and not await _other_active_admins(db, user.org_id, user.id):
        raise AppError(409, "LAST_ADMIN", "The organisation must keep at least one active Admin.")
    if user.is_active:
        before = _snapshot(user)
        user.is_active = False
        user.version += 1
        await revoke_user_sessions(db, user.id)
        await record_audit(
            db,
            org_id=principal.org_id,
            user_id=principal.user_id,
            action="user.deactivate",
            entity_type="user",
            entity_id=user.id,
            before=before,
            after=_snapshot(user),
        )
        await db.commit()
        await db.refresh(user)
    return UserOut.model_validate(user)


@router.post(
    "/{user_id}/reactivate", response_model=UserOut, responses=_ERRORS, summary="Reactivate a user"
)
async def reactivate_user(
    user_id: uuid.UUID,
    data: VersionIn,
    principal: Principal = Depends(_manage),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    user = await _get_user(db, principal.org_id, user_id)
    _check_version(user, data.version)
    if not user.is_active:
        before = _snapshot(user)
        user.is_active = True
        user.version += 1
        await record_audit(
            db,
            org_id=principal.org_id,
            user_id=principal.user_id,
            action="user.reactivate",
            entity_type="user",
            entity_id=user.id,
            before=before,
            after=_snapshot(user),
        )
        await db.commit()
        await db.refresh(user)
    return UserOut.model_validate(user)
