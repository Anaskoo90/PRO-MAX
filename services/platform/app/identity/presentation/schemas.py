"""Request/response schemas for the Identity API. Kept separate from
application-layer DTOs (app.identity.application.dtos) so the wire contract
can evolve independently of the internal DTO shape."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, model_validator


class LoginRequest(BaseModel):
    # The web dashboard authenticates with org_slug (Phase 2B) rather than
    # asking users to know their organization's raw UUID; internal/API
    # clients may still pass org_id directly — exactly one of the two must
    # be given.
    org_id: UUID | None = None
    org_slug: str | None = None
    email: EmailStr
    password: str
    remember_me: bool = False

    @model_validator(mode="after")
    def _exactly_one_org_identifier(self) -> LoginRequest:
        if (self.org_id is None) == (self.org_slug is None):
            raise ValueError("Provide exactly one of org_id or org_slug")
        return self


class MfaChallengeResponse(BaseModel):
    mfa_required: bool = True
    mfa_challenge_token: str
    available_factors: list[str]


class VerifyMfaChallengeRequest(BaseModel):
    challenge_token: str
    code: str
    remember_me: bool = False


class TokenResponse(BaseModel):
    access_token: str
    # null in cookie mode (X-GuildDesk-Auth: cookie): the refresh token is then delivered
    # only as an HttpOnly cookie. Always set for clients that do not opt in.
    refresh_token: str | None = None
    token_type: str = "Bearer"
    expires_in_seconds: int


class RefreshTokenRequest(BaseModel):
    # Required unless the request is in cookie mode, where the cookie carries it (a body
    # token is still accepted there once, to migrate an old stored session into the cookie).
    refresh_token: str | None = Field(default=None, min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: str | None = Field(default=None, min_length=1)


class UserProfileResponse(BaseModel):
    id: UUID
    org_id: UUID
    email: str
    display_name: str
    status: str
    mfa_enabled: bool
    avatar_storage_key: str | None
    preferences: dict[str, Any]
    username: str | None = None


class UpdateProfileRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)


class UpdatePreferencesRequest(BaseModel):
    preferences: dict[str, Any]


class SessionResponse(BaseModel):
    id: UUID
    device_label: str
    ip_address: str
    created_at: datetime
    expires_at: datetime
    is_current: bool


class SendVerificationRequest(BaseModel):
    pass


class VerifyEmailRequest(BaseModel):
    token: str


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class ChangeUsernameRequest(BaseModel):
    # Format rules are the domain's (Username); this only bounds the input size.
    username: str = Field(min_length=1, max_length=64)


class RequestEmailChangeRequest(BaseModel):
    new_email: str = Field(min_length=3, max_length=320)
    current_password: str = Field(min_length=1, max_length=128)


class ConfirmEmailChangeRequest(BaseModel):
    token: str = Field(min_length=16, max_length=128)


class RequestPasswordResetRequest(BaseModel):
    """The organization by id, or by slug (what people type on the sign-in page)."""

    org_id: UUID | None = None
    org_slug: str | None = Field(default=None, min_length=1, max_length=50)
    email: EmailStr

    @model_validator(mode="after")
    def _exactly_one_organization(self) -> RequestPasswordResetRequest:
        if (self.org_id is None) == (self.org_slug is None):
            raise ValueError("Give either org_id or org_slug")
        return self


class FindOrganizationsRequest(BaseModel):
    email: EmailStr


class RequestVerificationEmailRequest(BaseModel):
    org_slug: str = Field(min_length=1, max_length=50)
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(min_length=1, max_length=128)


class TotpEnrollmentResponse(BaseModel):
    factor_id: UUID
    secret: str
    provisioning_uri: str


class ConfirmTotpEnrollmentRequest(BaseModel):
    factor_id: UUID
    code: str


class CurrentMfaCodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class RecoveryCodesResponse(BaseModel):
    recovery_codes: list[str]


class OAuth2AuthorizationUrlResponse(BaseModel):
    authorization_url: str
    state: str
    # API clients: send this back as `binding` with the callback. Browsers (cookie mode) get
    # it in an HttpOnly cookie instead, so it is null here.
    binding: str | None = None


class OAuth2CallbackRequest(BaseModel):
    code: str
    state: str
    # Required for API clients (the value returned by /authorize). Ignored in cookie mode,
    # where only the cookie counts.
    binding: str | None = Field(default=None, max_length=128)


# --- Organization ---------------------------------------------------------


class RegisterOrganizationRequest(BaseModel):
    org_name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=50)
    owner_email: EmailStr
    owner_password: str = Field(min_length=1, max_length=128)
    owner_display_name: str = Field(min_length=1, max_length=200)


class OrganizationResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    owner_user_id: UUID
    status: str
    settings: dict[str, Any]
    description: str | None
    logo_url: str | None


class UpdateOrganizationRequest(BaseModel):
    # Phase 2B's Organization Settings foundation: name/slug/description/
    # logo_url only — deliberately not the freeform `settings` dict, which
    # PUT /organizations/{org_id}/settings still owns exclusively.
    name: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=2000)
    logo_url: str | None = Field(default=None, max_length=2000)


class UpdateOrganizationSettingsRequest(BaseModel):
    settings: dict[str, Any]


class TransferOwnershipRequest(BaseModel):
    new_owner_user_id: UUID


# --- Organization Invitations ------------------------------------------


class CreateInvitationRequest(BaseModel):
    email: EmailStr
    role_id: UUID


class InvitationResponse(BaseModel):
    id: UUID
    org_id: UUID
    email: str
    role_id: UUID
    invited_by_user_id: UUID
    status: str
    created_at: datetime
    expires_at: datetime


class AcceptInvitationRequest(BaseModel):
    token: str
    password: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=200)


# --- Teams ------------------------------------------------------------------


class CreateTeamRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    parent_team_id: UUID | None = None


class UpdateTeamRequest(BaseModel):
    name: str | None = None
    description: str | None = None


class SetTeamParentRequest(BaseModel):
    parent_team_id: UUID | None = None


class TeamResponse(BaseModel):
    id: UUID
    org_id: UUID
    name: str
    description: str
    parent_team_id: UUID | None


class AddTeamMemberRequest(BaseModel):
    user_id: UUID
    # Checked here so an unknown role is a 422, not an error inside the service.
    team_role: Literal["lead", "member"] = "member"


class UpdateTeamMemberRoleRequest(BaseModel):
    team_role: Literal["lead", "member"]


class TeamMembershipResponse(BaseModel):
    id: UUID
    team_id: UUID
    user_id: UUID
    team_role: str


# --- Roles & Permissions -----------------------------------------------------


class CreateRoleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""


class UpdateRoleRequest(BaseModel):
    name: str | None = None


class SetRoleParentRequest(BaseModel):
    parent_role_id: UUID | None = None


class RoleResponse(BaseModel):
    id: UUID
    org_id: UUID | None
    name: str
    description: str
    is_system_role: bool
    parent_role_id: UUID | None
    permission_ids: list[UUID]


class GrantPermissionRequest(BaseModel):
    permission_id: UUID


class AssignRoleRequest(BaseModel):
    user_id: UUID
    role_id: UUID


class PermissionResponse(BaseModel):
    id: UUID
    resource: str
    action: str
    description: str


class PermissionMatrixResponse(BaseModel):
    """Dashboard-friendly aggregation of two existing reads (the full
    permission catalog + this org's roles, each with their permission_ids)
    into one response — no change to permissions themselves, so the
    Roles page can render a roles x permissions grid without a second
    round trip or client-side join."""

    permissions: list[PermissionResponse]
    roles: list[RoleResponse]


# --- Security -----------------------------------------------------------


class TrustDeviceRequest(BaseModel):
    label: str = ""


class TrustedDeviceResponse(BaseModel):
    id: UUID
    label: str
    trusted_until: datetime


class AuditLogResponse(BaseModel):
    id: UUID
    org_id: UUID
    source: str
    category: str
    action: str
    actor_user_id: UUID | None
    resource_type: str
    resource_id: str
    ip_address: str | None
    metadata: dict[str, Any]
    occurred_at: datetime
