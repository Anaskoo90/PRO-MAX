"""Linking a member's Discord account to their GuildDesk account.

A member takes a one-time code from the website and types `/link-account <code>` in a Discord
server linked to their organization. From then on the same person is recognised on both sides:
tickets they handle in Discord, and orders and commissions recorded on the website, add up to one
person. One Discord account per member and one member per Discord account, per organization.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from app.discord_integration.application.discord_setup import _SETUP_CODE_ALPHABET
from app.discord_integration.domain.audit import DiscordAuditEventCategory, DiscordAuditLogRecord
from app.discord_integration.domain.exceptions import (
    DiscordAccountAlreadyLinkedError,
    GuildOrganizationNotActiveError,
    InsufficientDiscordPermissionError,
    InvalidMemberLinkCodeError,
    MemberLinkWrongServerError,
    MemberLinkNotFoundError,
)
from app.platform_core.security.hashing import hash_for_lookup
from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow

_CODE_LENGTH = 8
_CODE_TTL = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class MemberLinkCodeDTO:
    raw_code: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class MemberLinkDTO:
    user_id: UUID
    discord_user_id: str
    linked_at: datetime


def _dto(row) -> MemberLinkDTO:
    return MemberLinkDTO(user_id=row.user_id, discord_user_id=row.discord_user_id, linked_at=row.linked_at)


class MemberLinkService:
    def __init__(self, *, uow_factory, permission_checker, organization_lookup, token_pepper: str) -> None:
        self._uow_factory = uow_factory
        self._permissions = permission_checker
        self._organizations = organization_lookup
        self._pepper = token_pepper

    def _hash(self, raw_code: str) -> str:
        return hash_for_lookup(raw_code.strip().upper(), secret_pepper=self._pepper)

    async def request_code(self, *, org_id: OrgId, user_id: UserId) -> MemberLinkCodeDTO:
        """Any member, for their own account."""
        raw = "".join(secrets.choice(_SETUP_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
        expires_at = utcnow() + _CODE_TTL
        async with self._uow_factory() as uow:
            await uow.member_links.add_code(org_id=org_id, user_id=user_id, code_hash=self._hash(raw),
                                            expires_at=expires_at)
            await uow.commit()
        return MemberLinkCodeDTO(raw_code=raw, expires_at=expires_at)

    async def complete(self, *, raw_code: str, discord_guild_id: str, discord_user_id: str) -> MemberLinkDTO:
        """From the bot. The server must be linked to the code's organization."""
        async with self._uow_factory() as uow:
            used = await uow.member_links.consume_code(self._hash(raw_code))
            if used is None:
                raise InvalidMemberLinkCodeError()
            org_id, user_id = used
            guild = await uow.guild_links.get_by_discord_guild_id(discord_guild_id)
            if guild is None or not guild.is_active() or guild.org_id != org_id:
                raise MemberLinkWrongServerError()
            if not await self._organizations.is_org_active(org_id=OrgId(org_id)):
                raise GuildOrganizationNotActiveError()
            taken = await uow.member_links.get_by_discord_user(org_id=org_id, discord_user_id=discord_user_id)
            if taken is not None and taken.user_id != user_id:
                raise DiscordAccountAlreadyLinkedError()
            link = await uow.member_links.save(org_id=org_id, user_id=user_id, discord_user_id=discord_user_id,
                                               discord_guild_id=discord_guild_id)
            await uow.audit_logs.add(DiscordAuditLogRecord.create(
                org_id=OrgId(org_id), category=DiscordAuditEventCategory.MEMBER_LINK_CHANGE,
                action="discord_account_linked", actor_user_id=UserId(user_id), resource_type="member_link",
                resource_id=str(user_id), metadata={"discord_user_id": discord_user_id,
                                                    "discord_guild_id": discord_guild_id},
            ))
            result = _dto(link)
            await uow.commit()
            return result

    async def unlink(self, *, org_id: OrgId, actor_user_id: UserId, user_id: UUID) -> None:
        """Your own link, or anyone's if you manage the Discord integration."""
        if user_id != actor_user_id and not await self._permissions.has_permission(
            user_id=actor_user_id, org_id=org_id, resource="discord", action="manage_integration"
        ):
            raise InsufficientDiscordPermissionError()
        async with self._uow_factory() as uow:
            if not await uow.member_links.delete(org_id=org_id, user_id=user_id):
                raise MemberLinkNotFoundError(user_id)
            await uow.audit_logs.add(DiscordAuditLogRecord.create(
                org_id=org_id, category=DiscordAuditEventCategory.MEMBER_LINK_CHANGE,
                action="discord_account_unlinked", actor_user_id=actor_user_id, resource_type="member_link",
                resource_id=str(user_id),
            ))
            await uow.commit()

    async def list_links(self, *, org_id: OrgId) -> list[MemberLinkDTO]:
        """Who is who, for any member of the organization (names on tickets, reports, orders)."""
        async with self._uow_factory() as uow:
            return [_dto(row) for row in await uow.member_links.list_for_org(org_id)]
