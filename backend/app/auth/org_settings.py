"""/api/v1/settings: organisation policies (read: any user; write: `org.settings.manage`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Organization
from app.auth.schemas import OrgSettings, OrgSettingsOut, OrgSettingsUpdate
from app.core.deps import Principal, get_principal, require_permission
from app.core.errors import AppError
from app.core.permissions import Permission
from app.core.schemas import ErrorResponse
from app.database import get_db
from app.platform.audit import record_audit

router = APIRouter(prefix="/settings", tags=["Settings"])
_ERRORS = {code: {"model": ErrorResponse} for code in (400, 401, 403, 409)}


def effective_settings(org: Organization) -> OrgSettings:
    """Stored overrides merged over defaults (unknown keys are ignored)."""
    known = {k: v for k, v in (org.settings or {}).items() if k in OrgSettings.model_fields}
    return OrgSettings(**known)


@router.get("", response_model=OrgSettingsOut, responses=_ERRORS, summary="Organisation settings")
async def get_settings(
    principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
) -> OrgSettingsOut:
    org = await db.get(Organization, principal.org_id)
    assert org is not None
    return OrgSettingsOut(settings=effective_settings(org), version=org.version)


@router.patch(
    "", response_model=OrgSettingsOut, responses=_ERRORS, summary="Update organisation settings"
)
async def update_settings(
    data: OrgSettingsUpdate,
    principal: Principal = Depends(require_permission(Permission.ORG_SETTINGS_MANAGE)),
    db: AsyncSession = Depends(get_db),
) -> OrgSettingsOut:
    org = await db.get(Organization, principal.org_id, with_for_update=True)
    assert org is not None
    if org.version != data.version:
        raise AppError(
            409,
            "VERSION_CONFLICT",
            "Settings were changed by someone else. Reload and retry.",
            {"current_version": org.version},
        )
    current = effective_settings(org)
    changes = data.model_dump(exclude_unset=True, exclude={"version"})
    try:
        merged = OrgSettings(
            **{**current.model_dump(), **{k: v for k, v in changes.items() if v is not None}}
        )
    except ValidationError as exc:
        raise AppError(
            400,
            "VALIDATION_ERROR",
            "The request is invalid.",
            {
                "errors": [
                    {"loc": [str(p) for p in e["loc"]], "msg": e["msg"], "type": e["type"]}
                    for e in exc.errors()
                ]
            },
        ) from exc
    before = current.model_dump(mode="json")
    after = merged.model_dump(mode="json")
    if before != after:
        org.settings = after
        org.version += 1
        await record_audit(
            db,
            org_id=org.id,
            user_id=principal.user_id,
            action="settings.update",
            entity_type="organization",
            entity_id=org.id,
            before=before,
            after=after,
        )
        await db.commit()
        await db.refresh(org)
    return OrgSettingsOut(settings=effective_settings(org), version=org.version)
