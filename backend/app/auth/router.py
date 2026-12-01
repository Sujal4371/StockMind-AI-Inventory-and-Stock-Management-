"""/api/v1/auth: register, login, refresh, logout, password reset, me."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service
from app.auth.cookies import (
    CSRF_COOKIE,
    REFRESH_COOKIE,
    clear_session_cookies,
    set_session_cookies,
)
from app.auth.schemas import (
    LoginRequest,
    LogoutRequest,
    MeOut,
    OrganizationOut,
    PasswordResetConfirm,
    PasswordResetRequest,
    RefreshRequest,
    RegisterRequest,
    SessionOut,
    TokenDelivery,
    UserOut,
)
from app.core.deps import Principal, check_csrf, get_principal
from app.core.errors import AppError
from app.core.permissions import permissions_for
from app.core.ratelimit import limit_auth_by_ip, limit_refresh_by_ip
from app.core.schemas import ErrorResponse
from app.database import get_db

router = APIRouter(prefix="/auth", tags=["Authentication"])

_ERRORS = {
    400: {"model": ErrorResponse},
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
}


def _session_response(
    issued: service.IssuedSession,
    response: Response,
    delivery: TokenDelivery,
    keep_csrf: str | None = None,
) -> SessionOut:
    user = issued.user
    out = SessionOut(
        user=UserOut.model_validate(user),
        organization=OrganizationOut.model_validate(user.organization),
        permissions=sorted(p.value for p in permissions_for(user.role)),
        expires_in=issued.access_ttl,
    )
    if delivery == "body":
        out.access_token = issued.access_token
        out.refresh_token = issued.refresh_token
        out.token_type = "bearer"
    else:
        set_session_cookies(
            response,
            access=issued.access_token,
            access_ttl=issued.access_ttl,
            refresh=issued.refresh_token,
            csrf=keep_csrf or issued.csrf_token,
        )
    return out


@router.post(
    "/register",
    response_model=SessionOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    dependencies=[Depends(limit_auth_by_ip)],
    summary="Create an organisation and its first Admin",
)
async def register(
    data: RegisterRequest, response: Response, db: AsyncSession = Depends(get_db)
) -> SessionOut:
    issued = await service.register(db, data)
    return _session_response(issued, response, data.token_delivery)


@router.post(
    "/login",
    response_model=SessionOut,
    responses=_ERRORS,
    dependencies=[Depends(limit_auth_by_ip)],
    summary="Sign in",
)
async def login(
    data: LoginRequest, response: Response, db: AsyncSession = Depends(get_db)
) -> SessionOut:
    issued = await service.login(db, data.email, data.password)
    return _session_response(issued, response, data.token_delivery)


@router.post(
    "/refresh",
    response_model=SessionOut,
    responses=_ERRORS,
    dependencies=[Depends(limit_refresh_by_ip)],
    summary="Rotate the refresh token and issue a new access token",
)
async def refresh(
    request: Request,
    response: Response,
    data: RefreshRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> SessionOut:
    if data and data.refresh_token:
        issued = await service.refresh(db, data.refresh_token)
        return _session_response(issued, response, "body")
    cookie_token = request.cookies.get(REFRESH_COOKIE)
    if not cookie_token:
        raise AppError(401, "NOT_AUTHENTICATED", "No session to refresh.")
    check_csrf(request)
    try:
        issued = await service.refresh(db, cookie_token)
    except AppError:
        clear_session_cookies(response)
        raise
    # Keep the CSRF token stable across refreshes so in-flight requests stay valid.
    return _session_response(issued, response, "cookie", keep_csrf=request.cookies.get(CSRF_COOKIE))


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ERRORS,
    summary="Revoke the current session",
)
async def logout(
    request: Request, data: LogoutRequest | None = None, db: AsyncSession = Depends(get_db)
) -> Response:
    token = data.refresh_token if data and data.refresh_token else None
    if token is None and request.cookies.get(REFRESH_COOKIE):
        check_csrf(request)
        token = request.cookies[REFRESH_COOKIE]
    await service.logout(db, token)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookies(response)
    return response


@router.post(
    "/password-reset/request",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(limit_auth_by_ip)],
    responses=_ERRORS,
    summary="Request a password reset (always 202)",
)
async def password_reset_request(
    data: PasswordResetRequest, db: AsyncSession = Depends(get_db)
) -> dict[str, str]:
    await service.request_password_reset(db, data.email)
    return {"status": "accepted"}


@router.post(
    "/password-reset/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(limit_auth_by_ip)],
    responses=_ERRORS,
    summary="Set a new password with a reset token",
)
async def password_reset_confirm(
    data: PasswordResetConfirm, db: AsyncSession = Depends(get_db)
) -> Response:
    await service.confirm_password_reset(db, data.token, data.new_password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=MeOut, responses=_ERRORS, summary="Current user")
async def me(principal: Principal = Depends(get_principal)) -> MeOut:
    user = principal.user
    return MeOut(
        user=UserOut.model_validate(user),
        organization=OrganizationOut.model_validate(user.organization),
        permissions=sorted(p.value for p in principal.permissions),
    )
