"""Ticket conversation commands and queries for web and Discord callers."""

from __future__ import annotations

from datetime import datetime

from app.platform_core.shared_kernel.dtos import PagedResult
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.dtos import ReplyDeliveryDTO, TicketMessageDTO
from app.ticket_system.application.ports import GuildResolverPort, OrgPermissionCheckerPort
from app.ticket_system.domain.audit import (
    TicketAuditEventCategory,
    TicketAuditLogRecord,
)
from app.ticket_system.domain.entities import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    Ticket,
    TicketMessage,
    TicketStatus,
)
from app.ticket_system.domain.exceptions import (
    ClosedTicketMessageError,
    DiscordMessageConflictError,
    GuildNotLinkedForTicketsError,
    ReplyDeliveryConflictError,
    TicketMessageNotFoundError,
    TicketNotFoundError,
)

# How the bot picks up website replies: a lease long enough to post one message, and a few
# attempts before a reply is marked failed (staff can retry it from the website).
DELIVERY_LEASE_SECONDS = 60
DELIVERY_MAX_ATTEMPTS = 5
DELIVERY_BATCH = 10
HEARTBEAT_EVERY_SECONDS = 30
_LAST_BEAT: dict[str, datetime] = {}
from app.ticket_system.domain.value_objects import TicketActor


def _to_dto(message: TicketMessage) -> TicketMessageDTO:
    return TicketMessageDTO(
        id=message.id,
        org_id=message.org_id,
        ticket_id=message.ticket_id,
        body=message.body,
        author_discord_user_id=message.author_discord_user_id,
        author_user_id=message.author_user_id,
        discord_message_id=message.discord_message_id,
        is_internal=message.is_internal,
        created_at=message.created_at,
        delivery_status=message.delivery_status,
    )


def _bounded_sent_at(sent_at: datetime | None, ticket: Ticket) -> datetime | None:
    """When the bot replays a message after an outage it sends Discord's original time, so the
    transcript stays in order. Kept between the ticket's creation and now: a bot cannot backdate a
    message before the ticket existed or post one from the future."""
    if sent_at is None:
        return None
    if sent_at.tzinfo is None:
        return None
    now = utcnow()
    return min(max(sent_at, ticket.created_at), now)


class TicketMessageService:
    def __init__(
        self,
        *,
        uow_factory,
        permission_checker: OrgPermissionCheckerPort,
        guild_resolver: GuildResolverPort,
        member_names=None,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorization = TicketAuthorization(permission_checker=permission_checker)
        self._guild_resolver = guild_resolver
        self._member_names = member_names

    async def add_message(
        self,
        *,
        org_id: OrgId,
        actor_user_id: UserId,
        ticket_id: EntityId,
        body: str,
        is_internal: bool = False,
    ) -> TicketMessageDTO:
        await self._authorization.assert_permission(
            org_id=org_id, user_id=actor_user_id, action="update"
        )
        if is_internal:
            await self._authorization.assert_permission(
                org_id=org_id, user_id=actor_user_id, action="claim"
            )
        return await self._add(
            org_id=org_id,
            ticket_id=ticket_id,
            body=body,
            author=TicketActor(user_id=actor_user_id),
            actor_user_id=actor_user_id,
            is_internal=is_internal,
            # A public reply written here is posted in the ticket's Discord channel by the bot.
            deliver_to_discord=not is_internal,
        )

    async def retry_delivery(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, message_id: EntityId,
    ) -> TicketMessageDTO:
        """Send a reply that failed to reach Discord again."""
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="update")
        async with self._uow_factory() as uow:
            ticket = await self._get_web_ticket(uow, ticket_id=ticket_id, org_id=org_id)
            message = await uow.ticket_messages.get_by_id(message_id)
            if message is None or message.ticket_id != ticket.id:
                raise TicketMessageNotFoundError(message_id)
            if ticket.status == TicketStatus.CLOSED:
                raise ClosedTicketMessageError()
            if not await uow.ticket_messages.mark_delivery(
                message_id=message.id, status=DELIVERY_PENDING, now=utcnow(), only_from=(DELIVERY_FAILED,),
            ):
                raise ReplyDeliveryConflictError()
            await uow.commit()
            message.delivery_status = DELIVERY_PENDING
            return _to_dto(message)

    async def claim_deliveries_for_bot(self, *, discord_guild_ids: list[str]) -> list[ReplyDeliveryDTO]:
        """Hand the bot the website replies waiting in the servers it is in (linked ones only)."""
        linked: dict[str, OrgId] = {}
        for guild_id in dict.fromkeys(discord_guild_ids):
            org_id = await self._guild_resolver.resolve_org_id(discord_guild_id=guild_id)
            if org_id is not None:
                linked[guild_id] = OrgId(org_id)
        async with self._uow_factory() as uow:
            await self._record_bot_contact(uow, linked)
            leased = await uow.ticket_messages.claim_deliveries(
                discord_guild_ids=list(linked), now=utcnow(), limit=DELIVERY_BATCH,
                lease_seconds=DELIVERY_LEASE_SECONDS, max_attempts=DELIVERY_MAX_ATTEMPTS,
            )
            await uow.commit()
        deliveries = []
        for message, ticket in leased:
            # A server that moved to another organization must not post that organization's
            # earlier replies: those stay leased, then fail after their attempts.
            if linked.get(ticket.discord_guild_id) != OrgId(ticket.org_id):
                continue
            name = None
            if self._member_names is not None and message.author_user_id is not None:
                name = await self._member_names.display_name(org_id=ticket.org_id, user_id=message.author_user_id)
            deliveries.append(ReplyDeliveryDTO(
                message_id=message.id, ticket_id=ticket.id, discord_channel_id=ticket.discord_channel_id,
                body=message.body, author_name=name or "Support team",
            ))
        return deliveries

    async def _record_bot_contact(self, uow, linked: dict[str, OrgId]) -> None:
        """The bot asked for these servers' replies: it is alive (see application/ops.py).
        Written at most every 30 seconds per server, from this process."""
        now = utcnow()
        for guild_id, org_id in linked.items():
            last = _LAST_BEAT.get(guild_id)
            if last is None or (now - last).total_seconds() >= HEARTBEAT_EVERY_SECONDS:
                await uow.ops.beat(discord_guild_id=guild_id, org_id=org_id, at=now)
                _LAST_BEAT[guild_id] = now

    async def confirm_delivery_from_bot(self, *, message_id: EntityId, discord_message_id: str) -> TicketMessageDTO:
        """The bot posted the reply: remember the Discord message it became."""
        async with self._uow_factory() as uow:
            message = await uow.ticket_messages.get_by_id(message_id)
            if message is None:
                raise TicketMessageNotFoundError(message_id)
            ticket = await self._get_bot_ticket(uow, ticket_id=message.ticket_id)
            # A late confirmation still counts after the reply was marked failed: it did arrive.
            if not await uow.ticket_messages.mark_delivery(
                message_id=message.id, status=DELIVERY_SENT, now=utcnow(), discord_message_id=discord_message_id,
                only_from=(DELIVERY_PENDING, DELIVERY_FAILED),
            ):
                if message.delivery_status == DELIVERY_SENT and message.discord_message_id == discord_message_id:
                    return _to_dto(message)
                raise ReplyDeliveryConflictError()
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id,
                    category=TicketAuditEventCategory.TICKET_CHANGE,
                    action="ticket_reply_delivered",
                    actor_user_id=None,
                    resource_type="ticket_message",
                    resource_id=str(message.id),
                    metadata={"ticket_id": str(ticket.id), "discord_message_id": discord_message_id},
                )
            )
            await uow.commit()
        message.delivery_status = DELIVERY_SENT
        message.discord_message_id = discord_message_id
        return _to_dto(message)

    async def report_delivery_failure_from_bot(self, *, message_id: EntityId) -> None:
        """The bot can't post this reply at all (channel gone, no access): stop trying."""
        async with self._uow_factory() as uow:
            message = await uow.ticket_messages.get_by_id(message_id)
            if message is None:
                raise TicketMessageNotFoundError(message_id)
            await self._get_bot_ticket(uow, ticket_id=message.ticket_id)
            await uow.ticket_messages.mark_delivery(message_id=message.id, status=DELIVERY_FAILED, now=utcnow())
            await uow.commit()

    async def list_messages(
        self,
        *,
        org_id: OrgId,
        actor_user_id: UserId,
        ticket_id: EntityId,
        include_internal: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> PagedResult[TicketMessageDTO]:
        await self._authorization.assert_permission(
            org_id=org_id, user_id=actor_user_id, action="read"
        )
        if include_internal:
            await self._authorization.assert_permission(
                org_id=org_id, user_id=actor_user_id, action="claim"
            )
        async with self._uow_factory() as uow:
            await self._get_web_ticket(uow, ticket_id=ticket_id, org_id=org_id)
            messages, total = await uow.ticket_messages.list_for_ticket(
                org_id=org_id,
                ticket_id=ticket_id,
                include_internal=include_internal,
                offset=(page - 1) * page_size,
                limit=page_size,
            )
            return PagedResult(
                items=[_to_dto(message) for message in messages],
                total=total,
                page=page,
                page_size=page_size,
            )

    async def add_message_from_bot(
        self,
        *,
        ticket_id: EntityId,
        body: str,
        author_discord_user_id: str,
        discord_message_id: str,
        is_internal: bool = False,
        sent_at: datetime | None = None,
    ) -> TicketMessageDTO:
        async with self._uow_factory() as uow:
            ticket = await self._get_bot_ticket(uow, ticket_id=ticket_id)
        return await self._add(
            org_id=ticket.org_id,
            ticket_id=ticket_id,
            body=body,
            author=TicketActor(discord_user_id=author_discord_user_id),
            actor_user_id=None,
            discord_message_id=discord_message_id,
            is_internal=is_internal,
            verify_bot_access=True,
            sent_at=sent_at,
        )

    async def add_message_by_channel_from_bot(
        self,
        *,
        discord_channel_id: str,
        body: str,
        author_discord_user_id: str,
        discord_message_id: str,
        is_internal: bool = False,
        sent_at: datetime | None = None,
    ) -> TicketMessageDTO:
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_discord_channel_id(discord_channel_id)
            if ticket is None:
                raise TicketNotFoundError(discord_channel_id)
            await self._assert_bot_guild_access(ticket)
        return await self._add(
            org_id=ticket.org_id,
            ticket_id=ticket.id,
            body=body,
            author=TicketActor(discord_user_id=author_discord_user_id),
            actor_user_id=None,
            discord_message_id=discord_message_id,
            is_internal=is_internal,
            verify_bot_access=True,
            sent_at=sent_at,
        )

    async def list_messages_from_bot(
        self,
        *,
        ticket_id: EntityId,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[list[TicketMessageDTO], int]:
        async with self._uow_factory() as uow:
            ticket = await self._get_bot_ticket(uow, ticket_id=ticket_id)
            messages, total = await uow.ticket_messages.list_for_ticket(
                org_id=ticket.org_id,
                ticket_id=ticket.id,
                include_internal=True,
                offset=offset,
                limit=limit,
            )
            return [_to_dto(message) for message in messages], total

    async def _add(
        self,
        *,
        org_id: OrgId,
        ticket_id: EntityId,
        body: str,
        author: TicketActor,
        actor_user_id: UserId | None,
        discord_message_id: str | None = None,
        is_internal: bool = False,
        verify_bot_access: bool = False,
        sent_at: datetime | None = None,
        deliver_to_discord: bool = False,
    ) -> TicketMessageDTO:
        async with self._uow_factory() as uow:
            ticket = (
                await self._get_bot_ticket(uow, ticket_id=ticket_id)
                if verify_bot_access
                else await self._get_web_ticket(
                    uow, ticket_id=ticket_id, org_id=org_id
                )
            )
            if ticket.status == TicketStatus.CLOSED:
                raise ClosedTicketMessageError()

            if discord_message_id is not None:
                existing = await uow.ticket_messages.get_by_discord_message_id(
                    discord_message_id
                )
                if existing is not None:
                    if (
                        existing.org_id == ticket.org_id
                        and existing.ticket_id == ticket.id
                        and existing.body == body.strip()
                        and existing.author_discord_user_id == author.discord_user_id
                        and existing.is_internal == is_internal
                    ):
                        return _to_dto(existing)
                    raise DiscordMessageConflictError(discord_message_id)

            message = TicketMessage.create(
                org_id=ticket.org_id,
                ticket_id=ticket.id,
                body=body,
                author=author,
                discord_message_id=discord_message_id,
                is_internal=is_internal,
                created_at=_bounded_sent_at(sent_at, ticket),
                deliver_to_discord=deliver_to_discord,
            )
            if discord_message_id is None:
                await uow.ticket_messages.add(message)
                inserted = True
            else:
                persisted, inserted = await uow.ticket_messages.add_idempotent(
                    message
                )
                if not inserted:
                    if (
                        persisted.org_id == ticket.org_id
                        and persisted.ticket_id == ticket.id
                        and persisted.body == message.body
                        and persisted.author_discord_user_id
                        == message.author_discord_user_id
                        and persisted.is_internal == message.is_internal
                    ):
                        return _to_dto(persisted)
                    raise DiscordMessageConflictError(discord_message_id)
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=ticket.org_id,
                    category=TicketAuditEventCategory.TICKET_CHANGE,
                    action="ticket_message_added",
                    actor_user_id=actor_user_id,
                    resource_type="ticket_message",
                    resource_id=str(message.id),
                    metadata={
                        "ticket_id": str(ticket.id),
                        "is_internal": is_internal,
                        "author_discord_user_id": author.discord_user_id,
                        "discord_message_id": discord_message_id,
                    },
                )
            )
            await uow.commit()
            return _to_dto(message)

    async def _get_web_ticket(
        self, uow, *, ticket_id: EntityId, org_id: OrgId
    ) -> Ticket:
        ticket = await uow.tickets.get_by_id(ticket_id)
        if ticket is None or ticket.org_id != org_id:
            raise TicketNotFoundError(ticket_id)
        return ticket

    async def _get_bot_ticket(self, uow, *, ticket_id: EntityId) -> Ticket:
        ticket = await uow.tickets.get_by_id(ticket_id)
        if ticket is None:
            raise TicketNotFoundError(ticket_id)
        await self._assert_bot_guild_access(ticket)
        return ticket

    async def _assert_bot_guild_access(self, ticket: Ticket) -> None:
        resolved_org_id = await self._guild_resolver.resolve_org_id(
            discord_guild_id=ticket.discord_guild_id
        )
        if resolved_org_id is None or OrgId(resolved_org_id) != ticket.org_id:
            raise GuildNotLinkedForTicketsError(ticket.discord_guild_id)
