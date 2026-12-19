"""
Ticket Category submodule: create, list, get and update (rename,
deactivate, reactivate). There is no hard delete: existing tickets keep
their category, and a deactivated category is refused when a new ticket is
opened (TicketLifecycleService._create), which also retires its panel
button.

create_category is web-app-facing (JWT + ticket:manage_categories).
create_category_from_bot mirrors ticket_lifecycle.py's bot-facing methods
exactly: no GuildDesk permission check, org_id resolved from
discord_guild_id via the same GuildResolverPort — the bot's
/ticket-category-create command has no JWT-authenticated caller to check
GuildDesk RBAC against, only Discord's own "Manage Server" gate (checked
bot-side before this is ever called).

list_for_guild/get enforce organization ownership exactly like
TicketLifecycleService's equivalent read paths — required after a
confirmed cross-organization data leak in the pre-hardening version of
this file (a category fetched/listed with no org check at all). This
matters even under the bot's full-trust model: a Discord guild can be
unlinked and relinked to a *different* org (Discord Integration's
relink()), which would otherwise leave a stale, wrong-org category
visible under the same discord_guild_id. list_for_guild_from_bot mirrors
create_category_from_bot's org resolution for exactly this reason.
"""

from __future__ import annotations

from app.platform_core.errors.domain_exceptions import ConcurrencyConflictError

from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.dtos import TicketCategoryDTO, TicketPanelDTO
from app.ticket_system.application.ports import GuildResolverPort, OrgPermissionCheckerPort
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.entities import TicketCategory
from app.ticket_system.domain.exceptions import (
    GuildNotLinkedForTicketsError,
    TicketCategoryNotFoundError,
)


def _to_dto(category: TicketCategory) -> TicketCategoryDTO:
    return TicketCategoryDTO(
        id=category.id, org_id=category.org_id, discord_guild_id=category.discord_guild_id, name=category.name,
        discord_category_channel_id=category.discord_category_channel_id,
        staff_discord_role_ids=list(category.staff_discord_role_ids), is_active=category.is_active,
        version=category.version,
    )


class TicketCategoryService:
    def __init__(
        self, *, uow_factory, dispatcher: EventDispatcher, permission_checker: OrgPermissionCheckerPort,
        guild_resolver: GuildResolverPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._dispatcher = dispatcher
        self._authorization = TicketAuthorization(permission_checker=permission_checker)
        self._guild_resolver = guild_resolver

    async def _assert_guild_owned_by_org(
        self, *, discord_guild_id: str, org_id: OrgId
    ) -> None:
        resolved_org_id = await self._guild_resolver.resolve_org_id(
            discord_guild_id=discord_guild_id
        )
        if resolved_org_id is None or OrgId(resolved_org_id) != org_id:
            raise GuildNotLinkedForTicketsError(discord_guild_id)

    async def create_category(
        self, *, org_id: OrgId, actor_user_id: UserId, discord_guild_id: str, name: str,
        discord_category_channel_id: str, staff_discord_role_ids: list[str],
    ) -> TicketCategoryDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="manage_categories")
        await self._assert_guild_owned_by_org(
            discord_guild_id=discord_guild_id, org_id=org_id
        )
        return await self._create(
            org_id=org_id, discord_guild_id=discord_guild_id, name=name,
            discord_category_channel_id=discord_category_channel_id, staff_discord_role_ids=staff_discord_role_ids,
            actor_user_id=actor_user_id,
        )

    async def create_category_from_bot(
        self, *, discord_guild_id: str, name: str, discord_category_channel_id: str,
        staff_discord_role_ids: list[str],
    ) -> TicketCategoryDTO:
        org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=discord_guild_id)
        if org_id is None:
            raise GuildNotLinkedForTicketsError(discord_guild_id)
        return await self._create(
            org_id=OrgId(org_id), discord_guild_id=discord_guild_id, name=name,
            discord_category_channel_id=discord_category_channel_id, staff_discord_role_ids=staff_discord_role_ids,
            actor_user_id=None,
        )

    async def list_for_guild(
        self,
        *,
        org_id: OrgId,
        actor_user_id: UserId,
        discord_guild_id: str,
        active_only: bool = True,
    ) -> list[TicketCategoryDTO]:
        await self._authorization.assert_permission(
            org_id=org_id, user_id=actor_user_id, action="read"
        )
        await self._assert_guild_owned_by_org(
            discord_guild_id=discord_guild_id, org_id=org_id
        )
        return await self._list_for_guild(
            org_id=org_id,
            discord_guild_id=discord_guild_id,
            active_only=active_only,
        )

    async def _list_for_guild(
        self, *, org_id: OrgId, discord_guild_id: str, active_only: bool
    ) -> list[TicketCategoryDTO]:
        async with self._uow_factory() as uow:
            categories = await uow.ticket_categories.list_for_guild(discord_guild_id, active_only=active_only)
            return [_to_dto(c) for c in categories if c.org_id == org_id]

    async def record_panel_from_bot(
        self, *, discord_guild_id: str, discord_channel_id: str, discord_message_id: str,
        posted_by_discord_user_id: str | None,
    ) -> TicketPanelDTO:
        """The bot posted a ticket panel (/ticket-panel-post) in a server linked to an organization."""
        org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=discord_guild_id)
        if org_id is None:
            raise GuildNotLinkedForTicketsError(discord_guild_id)
        now = utcnow()
        async with self._uow_factory() as uow:
            await uow.ticket_panels.record(
                org_id=OrgId(org_id), discord_guild_id=discord_guild_id, discord_channel_id=discord_channel_id,
                discord_message_id=discord_message_id, posted_by_discord_user_id=posted_by_discord_user_id, at=now,
            )
            await uow.audit_logs.add(TicketAuditLogRecord.create(
                org_id=OrgId(org_id), category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_panel_posted",
                actor_user_id=None, resource_type="ticket_panel", resource_id=discord_message_id,
                metadata={"discord_guild_id": discord_guild_id, "discord_channel_id": discord_channel_id,
                          "posted_by_discord_user_id": posted_by_discord_user_id},
            ))
            await uow.commit()
        return TicketPanelDTO(discord_guild_id=discord_guild_id, discord_channel_id=discord_channel_id,
                              discord_message_id=discord_message_id, posted_at=now)

    async def list_panels(self, *, org_id: OrgId, actor_user_id: UserId) -> list[TicketPanelDTO]:
        """Where this organization's ticket panels were posted, newest first."""
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            rows = await uow.ticket_panels.list_for_org(org_id)
        return [TicketPanelDTO(discord_guild_id=r.discord_guild_id, discord_channel_id=r.discord_channel_id,
                               discord_message_id=r.discord_message_id, posted_at=r.posted_at) for r in rows]

    async def list_for_guild_from_bot(
        self, *, discord_guild_id: str, active_only: bool = True
    ) -> list[TicketCategoryDTO]:
        org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=discord_guild_id)
        if org_id is None:
            raise GuildNotLinkedForTicketsError(discord_guild_id)
        return await self._list_for_guild(
            org_id=OrgId(org_id),
            discord_guild_id=discord_guild_id,
            active_only=active_only,
        )

    async def get(
        self, *, org_id: OrgId, actor_user_id: UserId, category_id: EntityId
    ) -> TicketCategoryDTO:
        await self._authorization.assert_permission(
            org_id=org_id, user_id=actor_user_id, action="read"
        )
        async with self._uow_factory() as uow:
            category = await uow.ticket_categories.get_by_id(category_id)
            if category is None or category.org_id != org_id:
                raise TicketCategoryNotFoundError(category_id)
            await self._assert_guild_owned_by_org(
                discord_guild_id=category.discord_guild_id,
                org_id=category.org_id,
            )
            return _to_dto(category)

    async def update_category(
        self, *, org_id: OrgId, actor_user_id: UserId, category_id: EntityId, name: str | None = None,
        is_active: bool | None = None, expected_version: int | None = None,
    ) -> TicketCategoryDTO:
        """Rename and/or (de)activate. Optimistic versioning: two concurrent edits cannot both
        apply; the loser gets ConcurrencyConflictError (409) and re-reads. With
        `expected_version` (the version the editor's page loaded), an edit made from a stale
        page also gets 409 instead of silently overwriting someone else's change."""
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="manage_categories")
        async with self._uow_factory() as uow:
            category = await uow.ticket_categories.get_by_id(category_id)
            if category is None or category.org_id != org_id:
                raise TicketCategoryNotFoundError(category_id)
            await self._assert_guild_owned_by_org(discord_guild_id=category.discord_guild_id, org_id=org_id)
            if expected_version is not None and expected_version != category.version:
                raise ConcurrencyConflictError("TicketCategory", category_id)
            changes: dict[str, object] = {}
            if name is not None and name.strip() != category.name:
                changes["name"] = {"from": category.name, "to": name.strip()}
                category.rename(name)
            if is_active is not None and is_active != category.is_active:
                changes["is_active"] = {"from": category.is_active, "to": is_active}
                category.set_active(is_active)
            if not changes:
                return _to_dto(category)
            await uow.ticket_categories.update(category)
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE,
                    action="ticket_category_updated", actor_user_id=actor_user_id, resource_type="ticket_category",
                    resource_id=str(category.id), metadata=changes,
                )
            )
            await uow.commit()
            return _to_dto(category)

    async def _create(
        self, *, org_id: OrgId, discord_guild_id: str, name: str, discord_category_channel_id: str,
        staff_discord_role_ids: list[str], actor_user_id: UserId | None,
    ) -> TicketCategoryDTO:
        async with self._uow_factory() as uow:
            category = TicketCategory.create(
                org_id=org_id, discord_guild_id=discord_guild_id, name=name,
                discord_category_channel_id=discord_category_channel_id,
                staff_discord_role_ids=staff_discord_role_ids,
            )
            await uow.ticket_categories.add(category)
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE,
                    action="ticket_category_created", actor_user_id=actor_user_id, resource_type="ticket_category",
                    resource_id=str(category.id), metadata={"name": name},
                )
            )
            await uow.commit()
            return _to_dto(category)
