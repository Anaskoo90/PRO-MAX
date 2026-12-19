"""Anti-corruption layer: which Discord account each member linked (Discord Integration owns it)."""

from __future__ import annotations

from uuid import UUID

from app.discord_integration.application.member_links import MemberLinkService


class DiscordMemberLinksAdapter:
    def __init__(self, member_link_service: MemberLinkService) -> None:
        self._service = member_link_service

    async def discord_accounts(self, *, org_id: UUID) -> dict[UUID, str]:
        """GuildDesk user id -> linked Discord user id, for this organization's members."""
        return {link.user_id: link.discord_user_id for link in await self._service.list_links(org_id=org_id)}
