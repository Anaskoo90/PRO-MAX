"""In-memory fakes satisfying the Ticket System repository Protocols and
application ports — mirrors tests/boards/unit/fakes.py exactly."""

from __future__ import annotations

from app.platform_core.errors.domain_exceptions import ConcurrencyConflictError
from app.platform_core.shared_kernel.types import EntityId, OrgId
from app.ticket_system.domain.entities import (
    Ticket,
    TicketAttachment,
    TicketCategory,
    TicketMessage,
)


class FakeTicketRepository:
    def __init__(self) -> None:
        self.tickets: dict[EntityId, Ticket] = {}
        self._next_numbers: dict[OrgId, int] = {}

    async def get_by_id(self, ticket_id: EntityId) -> Ticket | None:
        return self.tickets.get(ticket_id)

    async def get_by_number(self, org_id: OrgId, ticket_number: int) -> Ticket | None:
        return next(
            (t for t in self.tickets.values() if t.org_id == org_id and t.ticket_number == ticket_number), None
        )

    async def get_by_discord_channel_id(self, discord_channel_id: str) -> Ticket | None:
        return next((t for t in self.tickets.values() if t.discord_channel_id == discord_channel_id), None)

    async def list_for_org(self, org_id: OrgId, *, offset: int = 0, limit: int = 50) -> list[Ticket]:
        matches = [t for t in self.tickets.values() if t.org_id == org_id]
        return matches[offset : offset + limit]

    async def search(
        self,
        org_id: OrgId,
        *,
        status: str | None = None,
        claimed_by_discord_user_id: str | None = None,
        sort=None,
        offset: int = 0,
        limit: int = 50,
        priority: str | None = None,
        escalated: bool | None = None,
        escalated_to_user_id=None,
        opener_discord_user_id=None,
    ):
        matches = [t for t in self.tickets.values() if t.org_id == org_id]
        if opener_discord_user_id is not None:
            matches = [t for t in matches if t.opener_discord_user_id == opener_discord_user_id]
        if priority is not None:
            matches = [t for t in matches if t.priority.value == priority]
        if escalated is not None:
            matches = [t for t in matches if (t.escalated_at is not None) == escalated]
        if escalated_to_user_id is not None:
            matches = [t for t in matches if t.escalated_to_user_id == escalated_to_user_id]
        if status is not None:
            matches = [t for t in matches if t.status.value == status]
        if claimed_by_discord_user_id is not None:
            matches = [t for t in matches if t.claimed_by_discord_user_id == claimed_by_discord_user_id]

        for sort_field in reversed(sort or []):
            matches.sort(key=lambda t: getattr(t, sort_field.field), reverse=sort_field.descending)
        if not sort:
            matches.sort(key=lambda t: t.created_at, reverse=True)

        total = len(matches)
        return matches[offset : offset + limit], total

    async def next_ticket_number(self, org_id: OrgId) -> int:
        current = self._next_numbers.get(org_id, 0) + 1
        self._next_numbers[org_id] = current
        return current

    async def add(self, ticket: Ticket) -> None:
        self.tickets[ticket.id] = ticket

    async def update(self, ticket: Ticket) -> None:
        self.tickets[ticket.id] = ticket


class FakeTicketCategoryRepository:
    def __init__(self) -> None:
        self.categories: dict[EntityId, TicketCategory] = {}

    async def get_by_id(self, category_id: EntityId) -> TicketCategory | None:
        return self.categories.get(category_id)

    async def list_for_guild(self, discord_guild_id: str, *, active_only: bool = True) -> list[TicketCategory]:
        matches = [c for c in self.categories.values() if c.discord_guild_id == discord_guild_id]
        if active_only:
            matches = [c for c in matches if c.is_active]
        return matches

    async def add(self, category: TicketCategory) -> None:
        self.categories[category.id] = category

    async def update(self, category: TicketCategory) -> None:
        existing = self.categories.get(category.id)
        if existing is not None and existing.version != category.version:
            raise ConcurrencyConflictError("TicketCategory", category.id)
        self.categories[category.id] = category


class FakeTicketMessageRepository:
    def __init__(self) -> None:
        self.messages: dict[EntityId, TicketMessage] = {}

    async def get_by_discord_message_id(
        self, discord_message_id: str
    ) -> TicketMessage | None:
        return next(
            (
                message
                for message in self.messages.values()
                if message.discord_message_id == discord_message_id
            ),
            None,
        )

    async def list_for_ticket(
        self,
        *,
        org_id: OrgId,
        ticket_id: EntityId,
        include_internal: bool,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[TicketMessage], int]:
        matches = [
            message
            for message in self.messages.values()
            if message.org_id == org_id and message.ticket_id == ticket_id
        ]
        if not include_internal:
            matches = [message for message in matches if not message.is_internal]
        matches.sort(key=lambda message: (message.created_at, message.id))
        return matches[offset : offset + limit], len(matches)

    async def add(self, message: TicketMessage) -> None:
        self.messages[message.id] = message

    async def add_idempotent(
        self, message: TicketMessage
    ) -> tuple[TicketMessage, bool]:
        if message.discord_message_id is not None:
            existing = await self.get_by_discord_message_id(
                message.discord_message_id
            )
            if existing is not None:
                return existing, False
        await self.add(message)
        return message, True


class FakeTicketAttachmentRepository:
    def __init__(self) -> None:
        self.attachments: dict[EntityId, TicketAttachment] = {}

    async def get_by_id(
        self, attachment_id: EntityId
    ) -> TicketAttachment | None:
        return self.attachments.get(attachment_id)

    async def get_by_discord_attachment_id(
        self, discord_attachment_id: str
    ) -> TicketAttachment | None:
        return next(
            (
                attachment
                for attachment in self.attachments.values()
                if attachment.discord_attachment_id == discord_attachment_id
            ),
            None,
        )

    async def list_for_ticket(
        self, *, org_id: OrgId, ticket_id: EntityId
    ) -> list[TicketAttachment]:
        return [
            attachment
            for attachment in self.attachments.values()
            if attachment.org_id == org_id and attachment.ticket_id == ticket_id
        ]

    async def add(self, attachment: TicketAttachment) -> None:
        self.attachments[attachment.id] = attachment

    async def delete(self, attachment_id: EntityId) -> None:
        self.attachments.pop(attachment_id, None)


class FakeTicketAuditLogRepository:
    def __init__(self) -> None:
        self.records: list = []

    async def add(self, record) -> None:
        self.records.append(record)

    async def list_for_org(self, org_id, *, category=None, limit: int = 50):
        results = [r for r in self.records if r.org_id == org_id]
        if category is not None:
            results = [r for r in results if r.category == category]
        return results[:limit]


class FakeOutboxWriter:
    def __init__(self) -> None:
        self.events: list = []

    async def append(self, event) -> None:
        self.events.append(event)


class FakeOrderPaymentRepository:
    """The payments ledger in memory; its month query joins the unit of work's orders."""

    def __init__(self, uow) -> None:
        self._uow = uow
        self.entries: list = []

    async def list_for_order(self, order_id) -> list:
        return sorted((e for e in self.entries if e.order_id == order_id), key=lambda e: e.recorded_at)

    async def add(self, entry) -> None:
        self.entries.append(entry)

    async def void(self, entry) -> None:
        return None  # the entry object itself was marked void

    async def commission_entries(self, *, org_id, start, end, user_id=None) -> list:
        orders = getattr(getattr(self._uow, "orders", None), "orders", {})
        return [
            (e, orders[e.order_id]) for e in sorted(self.entries, key=lambda e: e.recorded_at)
            if e.org_id == org_id and start <= e.recorded_at < end and e.voided_at is None
            and e.commission_user_id is not None and (user_id is None or e.commission_user_id == user_id)
        ]


class FakeTicketUnitOfWork:
    def __init__(self) -> None:
        self.order_payments = FakeOrderPaymentRepository(self)
        self.tickets = FakeTicketRepository()
        self.ticket_categories = FakeTicketCategoryRepository()
        self.ticket_messages = FakeTicketMessageRepository()
        self.ticket_attachments = FakeTicketAttachmentRepository()
        self.audit_logs = FakeTicketAuditLogRepository()
        self.outbox = FakeOutboxWriter()

    async def __aenter__(self) -> FakeTicketUnitOfWork:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class AllowAllPermissionChecker:
    async def has_permission(self, *, user_id, org_id, resource: str, action: str) -> bool:
        return True


class DenyAllPermissionChecker:
    async def has_permission(self, *, user_id, org_id, resource: str, action: str) -> bool:
        return False


class AllowOnlyActionsPermissionChecker:
    """Grants exactly the given set of `ticket:<action>` actions and denies
    everything else — lets a test prove *which* permission a service
    method actually checks, rather than just allow-everything/deny-
    everything."""

    def __init__(self, *, allowed_actions: set[str]) -> None:
        self._allowed_actions = allowed_actions

    async def has_permission(self, *, user_id, org_id, resource: str, action: str) -> bool:
        return action in self._allowed_actions


class FakeGuildResolver:
    def __init__(self, *, org_ids_by_guild: dict | None = None) -> None:
        self._org_ids_by_guild = org_ids_by_guild or {}

    async def resolve_org_id(self, *, discord_guild_id: str):
        return self._org_ids_by_guild.get(discord_guild_id)
