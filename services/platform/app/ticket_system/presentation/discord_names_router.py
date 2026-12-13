"""Discord display names: the bot reports them; the site reads them for its ticket pages."""

from __future__ import annotations

import re

from fastapi import Depends, Query
from pydantic import BaseModel, Field

from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.ticket_system.application.discord_names import MAX_NAMES_PER_CALL, DiscordNameService
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["tickets"])

_DISCORD_ID = r"^[0-9]{1,20}$"


class RememberNamesRequest(BaseModel):
    names: dict[str, str] = Field(max_length=MAX_NAMES_PER_CALL)


class RememberNamesResponse(BaseModel):
    stored: int


@router.put(
    "/discord/guilds/{discord_guild_id}/member-names",
    response_model=DataResponse[RememberNamesResponse],
    dependencies=[Depends(deps.require_bot_service_secret)],
    tags=["tickets-bot"],
)
async def remember_names_via_bot(
    discord_guild_id: str, request: RememberNamesRequest,
    service: DiscordNameService = Depends(deps.get_discord_name_service),
) -> DataResponse[RememberNamesResponse]:
    """Bot-facing: the display names of Discord users seen in this server (ID -> name)."""
    names = {uid: name for uid, name in request.names.items() if re.fullmatch(_DISCORD_ID, uid)}
    stored = await service.remember_from_bot(discord_guild_id=discord_guild_id, names=names)
    return DataResponse(data=RememberNamesResponse(stored=stored))


@router.get("/organizations/{org_id}/discord-member-names", response_model=DataResponse[dict[str, str]])
async def discord_member_names(
    org_id: str,
    ids: str = Query(max_length=MAX_NAMES_PER_CALL * 21, description="Comma-separated Discord user IDs"),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: DiscordNameService = Depends(deps.get_discord_name_service),
) -> DataResponse[dict[str, str]]:
    """Names for the given Discord user IDs; IDs without a known name are left out."""
    if path_uuid(org_id) != claims.org_id:
        raise ForbiddenError("Not your organization")
    wanted = [i for i in (part.strip() for part in ids.split(",")) if i]
    names = await service.names_for(org_id=claims.org_id, actor_user_id=claims.subject_user_id, discord_user_ids=wanted)
    return DataResponse(data=names)
