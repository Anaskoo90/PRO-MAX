"""
Ticket Lifecycle submodule. Phase 1A shipped create/close for authenticated
web-app callers only. Phase 1B adds claim/unclaim/transfer plus the
bot-facing call path this module's own docstring previously deferred:
methods suffixed `_from_bot` perform no GuildDesk permission check at all —
their trust boundary is the caller (presentation/bot_authentication.py's
shared-secret dependency, reused as-is from Discord Integration) plus,
before the bot ever calls them, a Discord "staff role" check on the
category's configured staff_discord_role_ids. See the Discord Setup
Wizard's Permission Model decision, carried forward here unchanged.

Web-app-facing methods are unchanged in shape from Phase 1A: always
`actor_user_id`, always a GuildDesk RBAC check, always org-scoped.
"""

from __future__ import annotations

from app.platform_core.api.sorting import SortField
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.events.integration_event import append_domain_events_to_outbox
from app.platform_core.shared_kernel.dtos import PagedResult
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.dtos import TicketDTO
from app.ticket_system.application.ports import GuildResolverPort, OrgPermissionCheckerPort
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.entities import Ticket, TicketMessage, TicketStatus
from app.ticket_system.domain.exceptions import (
    GuildNotLinkedForTicketsError,
    TicketChannelTakenError,
    TicketCategoryNotFoundError,
    TicketNotFoundError,
)
from app.ticket_system.domain.value_objects import TicketActor


REOPENED_NOTICE = "↩️ This ticket was reopened. You can reply here again."


def _to_dto(ticket: Ticket) -> TicketDTO:
    return TicketDTO(
        id=ticket.id, org_id=ticket.org_id, category_id=ticket.category_id,
        discord_guild_id=ticket.discord_guild_id,
        ticket_number=ticket.ticket_number, discord_channel_id=ticket.discord_channel_id, title=ticket.title,
        status=ticket.status.value, opener_discord_user_id=ticket.opener_discord_user_id,
        opener_user_id=ticket.opener_user_id, claimed_by_discord_user_id=ticket.claimed_by_discord_user_id,
        claimed_by_user_id=ticket.claimed_by_user_id, closed_at=ticket.closed_at,
        closed_by_discord_user_id=ticket.closed_by_discord_user_id, closed_by_user_id=ticket.closed_by_user_id,
        created_at=ticket.created_at,
        resolved_at=ticket.resolved_at, resolved_by_discord_user_id=ticket.resolved_by_discord_user_id,
        resolved_by_user_id=ticket.resolved_by_user_id,
        priority=ticket.priority.value, escalated_at=ticket.escalated_at,
        escalated_by_user_id=ticket.escalated_by_user_id, escalated_to_user_id=ticket.escalated_to_user_id,
        escalation_reason=ticket.escalation_reason,
    )


class TicketLifecycleService:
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

    async def _assert_bot_ticket_still_accessible(self, ticket: Ticket) -> None:
        """Reject stale ticket records after a Discord guild is relinked.

        Bot routes intentionally use one service credential, so their
        resource boundary is the guild's current organization link rather
        than a JWT organization claim.
        """
        await self._assert_guild_owned_by_org(
            discord_guild_id=ticket.discord_guild_id,
            org_id=ticket.org_id,
        )

    # --- Web-app-facing (JWT + GuildDesk RBAC) -----------------------------

    async def create_ticket(
        self, *, org_id: OrgId, actor_user_id: UserId, discord_guild_id: str, discord_channel_id: str, title: str,
        opener: TicketActor, category_id: EntityId | None = None,
    ) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="create")
        await self._assert_guild_owned_by_org(
            discord_guild_id=discord_guild_id, org_id=org_id
        )
        return await self._create(
            org_id=org_id, discord_guild_id=discord_guild_id, discord_channel_id=discord_channel_id, title=title,
            opener=opener, actor_user_id=actor_user_id, category_id=category_id,
        )

    async def close_ticket(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, actor: TicketActor,
    ) -> TicketDTO:
        # Same permission as claim/unclaim/transfer (not the member-baseline
        # ticket:update) — closing a ticket is a staff action, not something
        # every org member should be able to do to any other member's ticket.
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        return await self._close(ticket_id=ticket_id, org_id=org_id, actor=actor, actor_user_id=actor_user_id)

    async def claim_ticket(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, claimant: TicketActor,
    ) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        return await self._claim(ticket_id=ticket_id, org_id=org_id, claimant=claimant, actor_user_id=actor_user_id)

    async def unclaim_ticket(self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        return await self._unclaim(ticket_id=ticket_id, org_id=org_id, actor_user_id=actor_user_id)

    async def transfer_ticket(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, new_claimant: TicketActor,
    ) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        return await self._transfer(
            ticket_id=ticket_id, org_id=org_id, new_claimant=new_claimant, actor_user_id=actor_user_id,
        )

    async def resolve_ticket(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, actor: TicketActor,
    ) -> TicketDTO:
        # A staff action, like claim and close.
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        return await self._resolve(ticket_id=ticket_id, org_id=org_id, actor=actor, actor_user_id=actor_user_id)

    async def reopen_ticket(self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        return await self._reopen(ticket_id=ticket_id, org_id=org_id, actor_user_id=actor_user_id)

    async def resolve_ticket_from_bot(self, *, ticket_id: EntityId, actor: TicketActor) -> TicketDTO:
        return await self._resolve(ticket_id=ticket_id, org_id=None, actor=actor, actor_user_id=None)

    async def reopen_ticket_from_bot(self, *, ticket_id: EntityId) -> TicketDTO:
        return await self._reopen(ticket_id=ticket_id, org_id=None, actor_user_id=None)

    async def get(self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")

        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or ticket.org_id != org_id:
                raise TicketNotFoundError(ticket_id)
            return _to_dto(ticket)

    async def list_for_org(
        self, *, org_id: OrgId, actor_user_id: UserId, offset: int = 0, limit: int = 50
    ) -> list[TicketDTO]:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")

        async with self._uow_factory() as uow:
            tickets = await uow.tickets.list_for_org(org_id, offset=offset, limit=limit)
            return [_to_dto(t) for t in tickets]

    async def search_for_org(
        self,
        *,
        org_id: OrgId,
        actor_user_id: UserId,
        status: str | None = None,
        claimed_by_discord_user_id: str | None = None,
        sort: list[SortField] | None = None,
        page: int = 1,
        page_size: int = 50,
        priority: str | None = None,
        escalated: bool | None = None,
        escalated_to_user_id: UserId | None = None,
        opener_discord_user_id: str | None = None,
    ) -> PagedResult[TicketDTO]:
        """The dashboard's ticket-listing endpoint — same ticket:read
        permission as list_for_org, plus filtering/sorting/a real total
        count for pagination UI (list_for_org has neither; kept as-is
        rather than folded into this, since it's a simpler primitive other
        callers may still want)."""
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")

        async with self._uow_factory() as uow:
            tickets, total = await uow.tickets.search(
                org_id, status=status, claimed_by_discord_user_id=claimed_by_discord_user_id, sort=sort,
                offset=(page - 1) * page_size, limit=page_size, priority=priority, escalated=escalated,
                escalated_to_user_id=escalated_to_user_id, opener_discord_user_id=opener_discord_user_id,
            )
            return PagedResult(items=[_to_dto(t) for t in tickets], total=total, page=page, page_size=page_size)

    # --- Bot-facing (shared secret + Discord-side staff-role gate) --------

    async def get_by_discord_channel_id(self, *, discord_channel_id: str) -> TicketDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_discord_channel_id(discord_channel_id)
            if ticket is None:
                raise TicketNotFoundError(discord_channel_id)
            await self._assert_bot_ticket_still_accessible(ticket)
            return _to_dto(ticket)

    async def active_ticket_sync_state_from_bot(
        self, *, discord_guild_id: str, after_ticket_id: EntityId | None = None, limit: int = 200
    ) -> list[dict]:
        """For the bot's backfill: one page of the open or claimed tickets in this guild, each
        with the newest Discord message already archived (the checkpoint). The bot pages with
        `after_ticket_id` until a page comes back short, so every open ticket is covered, and
        asks `archived_ids_from_bot` which of the messages it reads are already held, so the
        payload stays small however long a channel is.
        The guild's current organization link is the boundary, as for every bot route: a
        relinked guild never sees the old organization's tickets."""
        org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=discord_guild_id)
        if org_id is None:
            raise GuildNotLinkedForTicketsError(discord_guild_id)
        async with self._uow_factory() as uow:
            tickets = await uow.tickets.list_active_for_guild(
                OrgId(org_id), discord_guild_id, after_id=after_ticket_id, limit=limit
            )
            last_ids = await uow.ticket_messages.last_discord_message_ids([t.id for t in tickets])
            return [
                {
                    "ticket_id": t.id,
                    "discord_channel_id": t.discord_channel_id,
                    "last_discord_message_id": last_ids.get(t.id),
                }
                for t in tickets
            ]

    async def archived_ids_from_bot(
        self, *, discord_channel_id: str, message_ids: list[str], attachment_ids: list[str]
    ) -> tuple[set[str], set[str]]:
        """Which of these Discord message and attachment IDs the channel's ticket already holds."""
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_discord_channel_id(discord_channel_id)
            if ticket is None:
                raise TicketNotFoundError(discord_channel_id)
            await self._assert_bot_ticket_still_accessible(ticket)
            messages = await uow.ticket_messages.archived_discord_message_ids(ticket.id, message_ids)
            attachments = await uow.ticket_attachments.archived_discord_attachment_ids(ticket.id, attachment_ids)
            return messages, attachments

    async def create_ticket_from_bot(
        self, *, discord_guild_id: str, discord_channel_id: str, category_id: EntityId,
        title: str, opener: TicketActor,
    ) -> TicketDTO:
        org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=discord_guild_id)
        if org_id is None:
            raise GuildNotLinkedForTicketsError(discord_guild_id)
        return await self._create(
            org_id=OrgId(org_id), discord_guild_id=discord_guild_id, discord_channel_id=discord_channel_id,
            title=title, opener=opener, actor_user_id=None, category_id=category_id,
        )

    async def claim_ticket_from_bot(self, *, ticket_id: EntityId, claimant: TicketActor) -> TicketDTO:
        return await self._claim(ticket_id=ticket_id, org_id=None, claimant=claimant, actor_user_id=None)

    async def unclaim_ticket_from_bot(self, *, ticket_id: EntityId) -> TicketDTO:
        return await self._unclaim(ticket_id=ticket_id, org_id=None, actor_user_id=None)

    async def transfer_ticket_from_bot(self, *, ticket_id: EntityId, new_claimant: TicketActor) -> TicketDTO:
        return await self._transfer(ticket_id=ticket_id, org_id=None, new_claimant=new_claimant, actor_user_id=None)

    async def close_ticket_from_bot(self, *, ticket_id: EntityId, actor: TicketActor) -> TicketDTO:
        return await self._close(ticket_id=ticket_id, org_id=None, actor=actor, actor_user_id=None)

    # --- Shared implementation ---------------------------------------------

    async def _create(
        self, *, org_id: OrgId, discord_guild_id: str, discord_channel_id: str, title: str, opener: TicketActor,
        actor_user_id: UserId | None, category_id: EntityId | None,
    ) -> TicketDTO:
        async with self._uow_factory() as uow:
            if category_id is not None:
                category = await uow.ticket_categories.get_by_id(category_id)
                if (
                    category is None
                    or category.org_id != org_id
                    or category.discord_guild_id != discord_guild_id
                    or not category.is_active
                ):
                    raise TicketCategoryNotFoundError(category_id)
            ticket_number = await uow.tickets.next_ticket_number(org_id)
            ticket = Ticket.create(
                org_id=org_id, discord_guild_id=discord_guild_id, ticket_number=ticket_number,
                discord_channel_id=discord_channel_id, title=title, opener=opener,
                category_id=category_id,
            )
            await uow.tickets.add(ticket)
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_created",
                    actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id),
                    metadata={
                        "discord_channel_id": discord_channel_id, "ticket_number": ticket_number,
                        "category_id": str(category_id) if category_id else None,
                        "opener_discord_user_id": opener.discord_user_id,
                        "opener_user_id": str(opener.user_id) if opener.user_id else None,
                    },
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)

    async def _claim(
        self, *, ticket_id: EntityId, org_id: OrgId | None, claimant: TicketActor, actor_user_id: UserId | None,
    ) -> TicketDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or (org_id is not None and ticket.org_id != org_id):
                raise TicketNotFoundError(ticket_id)
            if org_id is None:
                await self._assert_bot_ticket_still_accessible(ticket)

            ticket.claim(claimant=claimant)
            await uow.tickets.update(ticket)
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_claimed",
                    actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id),
                    metadata={"claimed_by_discord_user_id": claimant.discord_user_id},
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)

    async def _unclaim(
        self, *, ticket_id: EntityId, org_id: OrgId | None, actor_user_id: UserId | None,
    ) -> TicketDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or (org_id is not None and ticket.org_id != org_id):
                raise TicketNotFoundError(ticket_id)
            if org_id is None:
                await self._assert_bot_ticket_still_accessible(ticket)

            ticket.unclaim()
            await uow.tickets.update(ticket)
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_unclaimed",
                    actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id),
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)

    async def _resolve(
        self, *, ticket_id: EntityId, org_id: OrgId | None, actor: TicketActor, actor_user_id: UserId | None,
    ) -> TicketDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or (org_id is not None and ticket.org_id != org_id):
                raise TicketNotFoundError(ticket_id)
            if org_id is None:
                await self._assert_bot_ticket_still_accessible(ticket)
            ticket.resolve(actor=actor)
            await uow.tickets.update(ticket)
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_resolved",
                    actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id),
                    metadata={"resolved_by_discord_user_id": actor.discord_user_id},
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)

    async def _reopen(
        self, *, ticket_id: EntityId, org_id: OrgId | None, actor_user_id: UserId | None,
    ) -> TicketDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or (org_id is not None and ticket.org_id != org_id):
                raise TicketNotFoundError(ticket_id)
            if org_id is None:
                await self._assert_bot_ticket_still_accessible(ticket)
            was_closed = ticket.status == TicketStatus.CLOSED
            if was_closed:
                # A closed ticket's channel may have been given to a newer ticket since.
                current = await uow.tickets.get_by_discord_channel_id(ticket.discord_channel_id)
                if current is not None and current.id != ticket.id:
                    raise TicketChannelTakenError()
            ticket.reopen()
            await uow.tickets.update(ticket)
            if was_closed and org_id is not None and actor_user_id is not None:
                # Reopened on the website: this notice goes to the channel through the bot, which
                # also renames the channel back and unlocks it when it posts there.
                await uow.ticket_messages.add(
                    TicketMessage.create(
                        org_id=ticket.org_id, ticket_id=ticket.id, author=TicketActor(user_id=actor_user_id),
                        body=REOPENED_NOTICE, deliver_to_discord=True,
                    )
                )
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_reopened",
                    actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id),
                    metadata={"was_closed": was_closed},
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)

    async def _transfer(
        self, *, ticket_id: EntityId, org_id: OrgId | None, new_claimant: TicketActor, actor_user_id: UserId | None,
    ) -> TicketDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or (org_id is not None and ticket.org_id != org_id):
                raise TicketNotFoundError(ticket_id)
            if org_id is None:
                await self._assert_bot_ticket_still_accessible(ticket)

            ticket.transfer(new_claimant=new_claimant)
            await uow.tickets.update(ticket)
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE,
                    action="ticket_transferred", actor_user_id=actor_user_id, resource_type="ticket",
                    resource_id=str(ticket.id), metadata={"claimed_by_discord_user_id": new_claimant.discord_user_id},
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)

    async def _close(
        self, *, ticket_id: EntityId, org_id: OrgId | None, actor: TicketActor, actor_user_id: UserId | None,
    ) -> TicketDTO:
        """org_id is None only for the bot-facing path, where there is no
        separately-known org_id to cross-check against — the ticket_id
        itself (resolved from a Discord channel the bot is a member of) is
        the only scoping available."""
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or (org_id is not None and ticket.org_id != org_id):
                raise TicketNotFoundError(ticket_id)
            if org_id is None:
                await self._assert_bot_ticket_still_accessible(ticket)

            ticket.close(actor=actor)
            await uow.tickets.update(ticket)
            events = ticket.pull_domain_events()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="ticket_closed",
                    actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id),
                    metadata={"closed_by_discord_user_id": actor.discord_user_id},
                )
            )
            await append_domain_events_to_outbox(uow.outbox, events, org_id=ticket.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(ticket)
