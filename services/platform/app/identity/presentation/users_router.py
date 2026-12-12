"""User Management HTTP routes: registration, profile, avatar, preferences, lifecycle."""

from __future__ import annotations

from fastapi import Body, Depends, File, Query, UploadFile
from fastapi.responses import StreamingResponse

from app.identity.application.email_change import EmailChangeService
from app.identity.application.user_management import MAX_AVATAR_BYTES, UserManagementService
from app.identity.domain.exceptions import InvalidAvatarError
from app.identity.presentation import deps
from app.identity.presentation.authorization import require_permission
from app.identity.presentation.schemas import (
    ChangeUsernameRequest,
    ConfirmEmailChangeRequest,
    RequestEmailChangeRequest,
    UpdatePreferencesRequest,
    UpdateProfileRequest,
    UserProfileResponse,
)
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.security.token import TokenClaims
from app.platform_core.api.path_ids import path_uuid
from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError
from pydantic import BaseModel, Field

_MAX_SUSPEND_REASON = 500


class SuspendUserRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=_MAX_SUSPEND_REASON)

router = versioned_router(version="v1", tags=["users"])
_UPLOAD_READ_CHUNK_BYTES = 64 * 1024


def _to_response(dto) -> UserProfileResponse:
    return UserProfileResponse(
        id=dto.id,
        org_id=dto.org_id,
        email=dto.email,
        display_name=dto.display_name,
        status=dto.status,
        mfa_enabled=dto.mfa_enabled,
        avatar_storage_key=dto.avatar_storage_key,
        preferences=dto.preferences,
        username=dto.username,
    )


@router.get("/users/me", response_model=DataResponse[UserProfileResponse])
async def get_my_profile(
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:
    profile = await service.get_profile(user_id=claims.subject_user_id)
    return DataResponse(data=_to_response(profile))


@router.patch("/users/me", response_model=DataResponse[UserProfileResponse])
async def update_my_profile(
    request: UpdateProfileRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:
    profile = await service.update_profile(user_id=claims.subject_user_id, display_name=request.display_name)
    return DataResponse(data=_to_response(profile))


# --- Self-service account changes ------------------------------------------------------
# Every route below acts on the caller's own account (user and organization from the
# access token). Bearer-token authentication only: the refresh cookie is scoped to
# /api/v1/auth and is never sent here, so these routes need no CSRF token of their own.


@router.put("/users/me/username", response_model=DataResponse[UserProfileResponse])
async def change_my_username(
    request: ChangeUsernameRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:
    profile = await service.change_username(
        user_id=claims.subject_user_id, username=request.username
    )
    return DataResponse(data=_to_response(profile))


@router.post("/users/me/email/change", status_code=202)
async def request_my_email_change(
    request: RequestEmailChangeRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: EmailChangeService = Depends(deps.get_email_change_service),
) -> None:
    """Accepted, not done: the email changes only after confirmation from the new address."""
    await service.request_change(
        user_id=claims.subject_user_id,
        current_password=request.current_password,
        new_email=request.new_email,
    )


@router.post(
    "/users/me/email/change/confirm", response_model=DataResponse[UserProfileResponse]
)
async def confirm_my_email_change(
    request: ConfirmEmailChangeRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: EmailChangeService = Depends(deps.get_email_change_service),
) -> DataResponse[UserProfileResponse]:
    profile = await service.confirm_change(
        user_id=claims.subject_user_id,
        raw_token=request.token,
        current_session_id=claims.session_id,
    )
    return DataResponse(data=_to_response(profile))


@router.put("/users/me/avatar", response_model=DataResponse[UserProfileResponse])
async def update_my_avatar(
    file: UploadFile = File(...),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:
    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(_UPLOAD_READ_CHUNK_BYTES):
        size += len(chunk)
        if size > MAX_AVATAR_BYTES:
            raise InvalidAvatarError(
                f"Avatar exceeds the {MAX_AVATAR_BYTES} byte upload limit"
            )
        chunks.append(chunk)
    profile = await service.update_avatar(
        user_id=claims.subject_user_id,
        content=b"".join(chunks),
        content_type=file.content_type or "application/octet-stream",
    )
    return DataResponse(data=_to_response(profile))


@router.get("/users/me/avatar", response_class=StreamingResponse)
async def get_my_avatar(
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> StreamingResponse:
    avatar = await service.get_avatar(user_id=claims.subject_user_id)
    return StreamingResponse(
        avatar.chunks,
        media_type=avatar.content_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put("/users/me/preferences", response_model=DataResponse[UserProfileResponse])
async def update_my_preferences(
    request: UpdatePreferencesRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:
    profile = await service.update_preferences(user_id=claims.subject_user_id, preferences=request.preferences)
    return DataResponse(data=_to_response(profile))


@router.post("/users/me/deactivate", status_code=204)
async def deactivate_my_account(
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> None:
    await service.deactivate_account(user_id=claims.subject_user_id)


@router.post(
    "/users/{user_id}/suspend",
    response_model=DataResponse[UserProfileResponse],
    dependencies=[Depends(require_permission("user", "manage_status"))],
)
async def suspend_user(
    user_id: str,
    request: SuspendUserRequest | None = Body(default=None),
    reason: str | None = Query(
        default=None, max_length=_MAX_SUSPEND_REASON, deprecated=True,
        description="Deprecated: send the reason in the JSON body. Kept for one release for older clients.",
    ),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:
    """Admin action, now guarded by the same require_permission pattern as
    every comparable action in organizations_router.py — this previously
    had no authentication dependency at all.

    The reason belongs in the JSON body (`{"reason": "..."}`): a query string ends up in
    proxy and access logs. The `?reason=` form still works for one release."""

    chosen = request.reason if request is not None else reason
    if chosen is None:
        raise BusinessRuleViolationError("suspend_reason_required", "Give a reason for the suspension")
    profile = await service.suspend(
        org_id=claims.org_id,
        user_id=path_uuid(user_id),
        reason=chosen,
        actor_user_id=claims.subject_user_id,
    )
    return DataResponse(data=_to_response(profile))


@router.post(
    "/users/{user_id}/reactivate",
    response_model=DataResponse[UserProfileResponse],
    dependencies=[Depends(require_permission("user", "manage_status"))],
)
async def reactivate_user(
    user_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: UserManagementService = Depends(deps.get_user_management_service),
) -> DataResponse[UserProfileResponse]:

    profile = await service.reactivate(
        org_id=claims.org_id,
        user_id=path_uuid(user_id),
        actor_user_id=claims.subject_user_id,
    )
    return DataResponse(data=_to_response(profile))
