"""Discord display names for the people in an organization's tickets.

The archive stores Discord user IDs; the bot reports the names it sees (the person's server
nickname, else their global name, else their username) so the site can show "Mo" instead of
"Discord user 1234...". Names are per organization, refreshed whenever the bot sees the person
again, and readable by anyone who can read tickets.
"""

from __future__ import annotations

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application.ports import GuildResolverPort, OrgPermissionCheckerPort
from app.ticket_system.domain.exceptions import GuildNotLinkedForTicketsError, InsufficientTicketPermissionError

MAX_NAMES_PER_CALL = 100
MAX_NAME_LENGTH = 100


def clean_name(name: str) -> str | None:
    """Strip control characters and outer spaces; None when nothing printable is left."""
    cleaned = "".join(ch for ch in name if ch.isprintable()).strip()
    return cleaned[:MAX_NAME_LENGTH] or None


class DiscordNameService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort,
                 guild_resolver: GuildResolverPort) -> None:
        self._uow_factory = uow_factory
        self._checker = permission_checker
        self._guild_resolver = guild_resolver

    async def remember_from_bot(self, *, discord_guild_id: str, names: dict[str, str]) -> int:
        """Bot-facing (trusted by the bot secret): store the names seen in this guild."""
        org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=discord_guild_id)
        if org_id is None:
            raise GuildNotLinkedForTicketsError(discord_guild_id)
        cleaned = {uid: n for uid, raw in names.items() if (n := clean_name(raw))}
        if not cleaned:
            return 0
        async with self._uow_factory() as uow:
            await uow.discord_names.upsert(org_id, cleaned, utcnow())
            await uow.commit()
        return len(cleaned)

    async def names_for(self, *, org_id: OrgId, actor_user_id: UserId, discord_user_ids: list[str]) -> dict[str, str]:
        if not await self._checker.has_permission(user_id=actor_user_id, org_id=org_id, resource="ticket",
                                                  action="read"):
            raise InsufficientTicketPermissionError("read")
        wanted = list(dict.fromkeys(discord_user_ids))[:MAX_NAMES_PER_CALL]
        if not wanted:
            return {}
        async with self._uow_factory() as uow:
            return await uow.discord_names.get_many(org_id, wanted)
