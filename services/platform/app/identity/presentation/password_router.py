"""Password Management HTTP routes."""

from __future__ import annotations

from fastapi import Depends, Request

from app.identity.application.password_management import PasswordManagementService
from app.identity.presentation import deps
from app.platform_core.api.client_ip import get_client_ip
from app.identity.presentation.schemas import (
    ChangePasswordRequest,
    RequestPasswordResetRequest,
    ResetPasswordRequest,
)
from app.platform_core.api.versioning import versioned_router
from app.platform_core.security.token import TokenClaims

router = versioned_router(version="v1", tags=["password"])


@router.post("/users/me/password/change", status_code=204)
async def change_password(
    request: ChangePasswordRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: PasswordManagementService = Depends(deps.get_password_management_service),
) -> None:
    await service.change_password(
        user_id=claims.subject_user_id,
        current_password=request.current_password,
        new_password=request.new_password,
        current_session_id=claims.session_id,
    )


@router.post("/auth/password/forgot", status_code=204)
async def request_password_reset(
    request: RequestPasswordResetRequest,
    http_request: Request,
    service: PasswordManagementService = Depends(deps.get_password_management_service),
) -> None:
    """Always 204, whether or not the organization or account exists."""
    await service.request_password_reset(
        org_id=request.org_id,
        org_slug=request.org_slug,
        email=str(request.email),
        ip_address=get_client_ip(http_request),
    )


@router.post("/auth/password/reset", status_code=204)
async def reset_password(
    request: ResetPasswordRequest,
    service: PasswordManagementService = Depends(deps.get_password_management_service),
) -> None:
    await service.reset_password(raw_token=request.token, new_password=request.new_password)
