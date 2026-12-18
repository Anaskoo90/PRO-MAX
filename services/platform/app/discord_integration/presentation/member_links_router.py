"""Linking a member's Discord account to their GuildDesk account.

Website: a member asks for a one-time code, sees who is linked, unlinks.
Bot: completes a link when the member types /link-account <code> in a linked server.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import Depends
from pydantic import BaseModel, Field

from app.discord_integration.application.member_links import MemberLinkDTO, MemberLinkService
from app.discord_integration.presentation import deps
from app.discord_integration.presentation.bot_authentication import require_bot_service_secret
from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims

router = versioned_router(version="v1", tags=["discord-integration"])


class MemberLinkCodeResponse(BaseModel):
    code: str
    expires_at: datetime
    command: str


class MemberLinkResponse(BaseModel):
    user_id: UUID
    discord_user_id: str
    linked_at: datetime


class CompleteMemberLinkRequest(BaseModel):
    code: str = Field(min_length=4, max_length=32)
    discord_guild_id: str = Field(min_length=1, max_length=32)
    discord_user_id: str = Field(min_length=1, max_length=32)


def _response(dto: MemberLinkDTO) -> MemberLinkResponse:
    return MemberLinkResponse(user_id=dto.user_id, discord_user_id=dto.discord_user_id, linked_at=dto.linked_at)


def _org(org_id: str, claims: TokenClaims) -> UUID:
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    return parsed


@router.post("/organizations/{org_id}/discord/member-link-code", response_model=DataResponse[MemberLinkCodeResponse])
async def request_member_link_code(
    org_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: MemberLinkService = Depends(deps.get_member_link_service),
) -> DataResponse[MemberLinkCodeResponse]:
    """A one-time code (10 minutes) for the signed-in member's own Discord account."""
    code = await service.request_code(org_id=_org(org_id, claims), user_id=claims.subject_user_id)
    return DataResponse(data=MemberLinkCodeResponse(code=code.raw_code, expires_at=code.expires_at,
                                                    command=f"/link-account code:{code.raw_code}"))


@router.get("/organizations/{org_id}/discord/member-links", response_model=DataResponse[list[MemberLinkResponse]])
async def list_member_links(
    org_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: MemberLinkService = Depends(deps.get_member_link_service),
) -> DataResponse[list[MemberLinkResponse]]:
    return DataResponse(data=[_response(d) for d in await service.list_links(org_id=_org(org_id, claims))])


@router.delete("/organizations/{org_id}/discord/member-links/{user_id}", status_code=204)
async def unlink_member(
    org_id: str,
    user_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: MemberLinkService = Depends(deps.get_member_link_service),
) -> None:
    await service.unlink(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, user_id=path_uuid(user_id))


@router.post(
    "/discord/member-links",
    response_model=DataResponse[MemberLinkResponse],
    dependencies=[Depends(require_bot_service_secret)],
)
async def complete_member_link(
    request: CompleteMemberLinkRequest,
    service: MemberLinkService = Depends(deps.get_member_link_service),
) -> DataResponse[MemberLinkResponse]:
    link = await service.complete(raw_code=request.code, discord_guild_id=request.discord_guild_id,
                                  discord_user_id=request.discord_user_id)
    return DataResponse(data=_response(link))
