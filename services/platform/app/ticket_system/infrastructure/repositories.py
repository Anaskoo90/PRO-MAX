"""SQLAlchemy-backed implementations of the Ticket System repository Protocols."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import Numeric, String, case, cast, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import UUID as PG_UUID_TYPE
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform_core.api.sorting import SortField
from app.platform_core.persistence.optimistic_lock import claim_version
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.entities import (
    Ticket,
    TicketAttachment,
    TicketCategory,
    TicketMessage,
)
from app.ticket_system.infrastructure import mappers
from app.ticket_system.domain.commissions import CommissionKind, CommissionRule
from app.ticket_system.domain.staffing import LeaveRequest, LeaveStatus, Shift
from app.ticket_system.domain.orders import (
    FulfillmentStatus,
    Order,
    OrderPayment,
    PaymentKind,
    PaymentMethod,
    PaymentStatus,
)
from app.ticket_system.infrastructure.orm_models import (
    DiscordMemberNameOrmModel,
    LeaveRequestOrmModel,
    ShiftOrmModel,
    StaffingSettingsOrmModel,
    BotHeartbeatOrmModel,
    TicketPanelOrmModel,
    OpsAlertOrmModel,
    CommissionApprovalOrmModel,
    CommissionRuleOrmModel,
    OrderNumberSequenceOrmModel,
    OrderOrmModel,
    OrderPaymentOrmModel,
    TicketAttachmentOrmModel,
    ServerErrorOrmModel,
    TicketAuditLogOrmModel,
    TicketCategoryOrmModel,
    TicketMessageOrmModel,
    TicketNumberSequenceOrmModel,
    TicketOrmModel,
)

# Only fields with a real column behind them — no speculative sort/filter surface ahead of
# columns that don't exist yet.
_SORTABLE_COLUMNS = {
    "created_at": TicketOrmModel.created_at,
    "ticket_number": TicketOrmModel.ticket_number,
    "status": TicketOrmModel.status,
    # By urgency, not alphabetically: "-priority" puts urgent first.
    "priority": case(
        {"low": 0, "normal": 1, "high": 2, "urgent": 3}, value=TicketOrmModel.priority, else_=1
    ),
}


async def _archived_among(session, model, id_column, ticket_id, discord_ids) -> set[str]:
    """Which of `discord_ids` this ticket already holds (the bot's backfill skips these)."""
    wanted = list({str(i) for i in discord_ids})
    if not wanted:
        return set()
    stmt = select(id_column).where(model.ticket_id == ticket_id, id_column.in_(wanted))
    return {str(v) for v in (await session.execute(stmt)).scalars().all()}


class SqlAlchemyTicketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, ticket_id: EntityId) -> Ticket | None:
        row = await self._session.get(TicketOrmModel, ticket_id)
        return mappers.ticket_to_domain(row) if row else None

    async def get_by_number(self, org_id: OrgId, ticket_number: int) -> Ticket | None:
        stmt = select(TicketOrmModel).where(
            TicketOrmModel.org_id == org_id, TicketOrmModel.ticket_number == ticket_number
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.ticket_to_domain(row) if row else None

    async def get_by_discord_channel_id(self, discord_channel_id: str) -> Ticket | None:
        """A channel can be reused after its ticket closes (the partial-
        unique index only forbids two *active* tickets sharing a channel,
        not a closed one being followed by a new one) — so more than one
        row can share discord_channel_id over time. The most recently
        created one is always the current ticket for that channel."""
        stmt = (
            select(TicketOrmModel)
            .where(TicketOrmModel.discord_channel_id == discord_channel_id)
            .order_by(TicketOrmModel.created_at.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.ticket_to_domain(row) if row else None

    async def list_for_org(self, org_id: OrgId, *, offset: int = 0, limit: int = 50) -> list[Ticket]:
        stmt = (
            select(TicketOrmModel)
            .where(TicketOrmModel.org_id == org_id)
            .order_by(TicketOrmModel.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_to_domain(r) for r in rows]

    async def search(
        self,
        org_id: OrgId,
        *,
        status: str | None = None,
        claimed_by_discord_user_id: str | None = None,
        sort: list[SortField] | None = None,
        offset: int = 0,
        limit: int = 50,
        priority: str | None = None,
        escalated: bool | None = None,
        escalated_to_user_id: UserId | None = None,
        opener_discord_user_id: str | None = None,
    ) -> tuple[list[Ticket], int]:
        filters = [TicketOrmModel.org_id == org_id]
        if opener_discord_user_id is not None:
            filters.append(TicketOrmModel.opener_discord_user_id == opener_discord_user_id)
        if priority is not None:
            filters.append(TicketOrmModel.priority == priority)
        if escalated is not None:
            filters.append(
                TicketOrmModel.escalated_at.is_not(None) if escalated else TicketOrmModel.escalated_at.is_(None)
            )
        if escalated_to_user_id is not None:
            filters.append(TicketOrmModel.escalated_to_user_id == escalated_to_user_id)
        if status is not None:
            filters.append(TicketOrmModel.status == status)
        if claimed_by_discord_user_id is not None:
            filters.append(TicketOrmModel.claimed_by_discord_user_id == claimed_by_discord_user_id)

        count_stmt = select(func.count()).select_from(TicketOrmModel).where(*filters)
        total = (await self._session.execute(count_stmt)).scalar_one()

        stmt = select(TicketOrmModel).where(*filters)
        for sort_field in sort or []:
            column = _SORTABLE_COLUMNS[sort_field.field]
            stmt = stmt.order_by(column.desc() if sort_field.descending else column.asc())
        if not sort:
            stmt = stmt.order_by(TicketOrmModel.created_at.desc())
        stmt = stmt.offset(offset).limit(limit)

        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_to_domain(r) for r in rows], total

    async def list_open_or_claimed(self, org_id: OrgId) -> list[Ticket]:
        """The tickets automatic sharing out looks at: waiting for someone, or being handled."""
        stmt = (
            select(TicketOrmModel)
            .where(TicketOrmModel.org_id == org_id, TicketOrmModel.status.in_(("open", "claimed")))
            .order_by(TicketOrmModel.created_at.asc(), TicketOrmModel.id.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_to_domain(r) for r in rows]

    async def list_active_for_guild(
        self, org_id: OrgId, discord_guild_id: str, *, after_id: EntityId | None = None, limit: int = 200
    ) -> list[Ticket]:
        """Open and claimed tickets of one organization in one Discord guild (the bot's backfill
        set), one page at a time in id order (ids are UUIDv7, so oldest first): pass the last
        ticket's id as `after_id` for the next page."""
        conditions = [
            TicketOrmModel.org_id == org_id,
            TicketOrmModel.discord_guild_id == discord_guild_id,
            TicketOrmModel.status.in_(("open", "claimed", "resolved")),
        ]
        if after_id is not None:
            conditions.append(TicketOrmModel.id > after_id)
        stmt = select(TicketOrmModel).where(*conditions).order_by(TicketOrmModel.id.asc()).limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_to_domain(r) for r in rows]

    async def next_ticket_number(self, org_id: OrgId) -> int:
        """Atomic upsert-and-increment: a fresh org starts at 1; each
        subsequent call bumps and returns the next number. INSERT ... ON
        CONFLICT keeps this a single round-trip and safe under concurrent
        calls for the same org (the row-level lock taken by the UPDATE arm
        serializes concurrent callers)."""
        stmt = (
            pg_insert(TicketNumberSequenceOrmModel)
            .values(org_id=org_id, next_number=1)
            .on_conflict_do_update(
                index_elements=[TicketNumberSequenceOrmModel.org_id],
                set_={"next_number": TicketNumberSequenceOrmModel.next_number + 1},
            )
            .returning(TicketNumberSequenceOrmModel.next_number)
        )
        result = await self._session.execute(stmt)
        return result.scalar_one()

    async def add(self, ticket: Ticket) -> None:
        self._session.add(mappers.ticket_to_orm(ticket))

    async def update(self, ticket: Ticket) -> None:
        row = await claim_version(
            self._session, TicketOrmModel, ticket.id, ticket.version, entity_name="Ticket"
        )
        mappers.ticket_to_orm(ticket, row)
        row.version = ticket.version + 1
        ticket.version += 1


class SqlAlchemyTicketCategoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, category_id: EntityId) -> TicketCategory | None:
        row = await self._session.get(TicketCategoryOrmModel, category_id)
        return mappers.ticket_category_to_domain(row) if row else None

    async def list_for_guild(self, discord_guild_id: str, *, active_only: bool = True) -> list[TicketCategory]:
        stmt = select(TicketCategoryOrmModel).where(TicketCategoryOrmModel.discord_guild_id == discord_guild_id)
        if active_only:
            stmt = stmt.where(TicketCategoryOrmModel.is_active.is_(True))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_category_to_domain(r) for r in rows]

    async def add(self, category: TicketCategory) -> None:
        self._session.add(mappers.ticket_category_to_orm(category))

    async def update(self, category: TicketCategory) -> None:
        row = await claim_version(
            self._session,
            TicketCategoryOrmModel,
            category.id,
            category.version,
            entity_name="TicketCategory",
        )
        mappers.ticket_category_to_orm(category, row)
        row.version = category.version + 1
        category.version += 1


class SqlAlchemyTicketMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_discord_message_id(
        self, discord_message_id: str
    ) -> TicketMessage | None:
        stmt = select(TicketMessageOrmModel).where(
            TicketMessageOrmModel.discord_message_id == discord_message_id
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.ticket_message_to_domain(row) if row else None

    async def list_for_ticket(
        self,
        *,
        org_id: OrgId,
        ticket_id: EntityId,
        include_internal: bool,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[TicketMessage], int]:
        filters = [
            TicketMessageOrmModel.org_id == org_id,
            TicketMessageOrmModel.ticket_id == ticket_id,
        ]
        if not include_internal:
            filters.append(TicketMessageOrmModel.is_internal.is_(False))

        count_stmt = (
            select(func.count())
            .select_from(TicketMessageOrmModel)
            .where(*filters)
        )
        total = (await self._session.execute(count_stmt)).scalar_one()
        stmt = (
            select(TicketMessageOrmModel)
            .where(*filters)
            .order_by(
                TicketMessageOrmModel.created_at.asc(),
                TicketMessageOrmModel.id.asc(),
            )
            .offset(offset)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_message_to_domain(row) for row in rows], total

    async def add(self, message: TicketMessage) -> None:
        self._session.add(mappers.ticket_message_to_orm(message))

    async def get_by_id(self, message_id: EntityId) -> TicketMessage | None:
        row = await self._session.get(TicketMessageOrmModel, message_id)
        return mappers.ticket_message_to_domain(row) if row else None

    async def claim_deliveries(
        self, *, discord_guild_ids: list[str], now: datetime, limit: int, lease_seconds: int, max_attempts: int,
    ) -> list[tuple[TicketMessage, TicketOrmModel]]:
        """Lease the oldest website replies waiting for the bot in these servers.

        A leased reply is not handed out again until its lease runs out, so a bot that died
        mid-send gets it back later; SKIP LOCKED keeps two bots from taking the same one. A
        reply that ran out of attempts, or whose ticket was closed meanwhile, is marked failed.
        """
        message, ticket = TicketMessageOrmModel, TicketOrmModel
        free = or_(message.delivery_lease_until.is_(None), message.delivery_lease_until < now)
        await self._session.execute(
            update(message)
            .where(message.delivery_status == "pending", free, or_(
                message.delivery_attempts >= max_attempts,
                message.ticket_id.in_(select(ticket.id).where(ticket.status == "closed")),
            ))
            .values(delivery_status="failed", delivery_lease_until=None)
        )
        if not discord_guild_ids:
            return []
        candidates = (
            select(message.id)
            .join(ticket, ticket.id == message.ticket_id)
            .where(message.delivery_status == "pending", free, ticket.discord_guild_id.in_(discord_guild_ids))
            .order_by(message.created_at, message.id)
            .limit(limit)
            .with_for_update(of=message, skip_locked=True)
        )
        leased = (
            await self._session.execute(
                update(message)
                .where(message.id.in_(candidates.scalar_subquery()))
                .values(
                    delivery_attempts=message.delivery_attempts + 1,
                    delivery_lease_until=now + timedelta(seconds=lease_seconds),
                )
                .returning(message.id)
                .execution_options(synchronize_session=False)
            )
        ).scalars().all()
        if not leased:
            return []
        rows = (
            await self._session.execute(
                select(message, ticket)
                .join(ticket, ticket.id == message.ticket_id)
                .where(message.id.in_(leased))
                .order_by(message.created_at, message.id)
                .execution_options(populate_existing=True)
            )
        ).all()
        return [(mappers.ticket_message_to_domain(m), t) for m, t in rows]

    async def mark_delivery(
        self, *, message_id: EntityId, status: str, now: datetime, discord_message_id: str | None = None,
        only_from: tuple[str, ...] = ("pending",),
    ) -> bool:
        """Move a reply's delivery to `status` if it is currently in one of `only_from`."""
        values: dict = {"delivery_status": status, "delivery_lease_until": None}
        if status == "sent":
            values.update(delivered_at=now, discord_message_id=discord_message_id)
        if status == "pending":
            values.update(delivery_attempts=0)
        result = await self._session.execute(
            update(TicketMessageOrmModel)
            .where(TicketMessageOrmModel.id == message_id, TicketMessageOrmModel.delivery_status.in_(only_from))
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def last_discord_message_ids(self, ticket_ids: list[EntityId]) -> dict[EntityId, str]:
        """Highest stored Discord message ID per ticket. Discord IDs are snowflakes that grow with
        time, so the numeric maximum is the newest message the archive already holds."""
        if not ticket_ids:
            return {}
        stmt = (
            select(
                TicketMessageOrmModel.ticket_id,
                func.max(func.cast(TicketMessageOrmModel.discord_message_id, Numeric)),
            )
            .where(
                TicketMessageOrmModel.ticket_id.in_(ticket_ids),
                TicketMessageOrmModel.discord_message_id.is_not(None),
                TicketMessageOrmModel.discord_message_id.regexp_match("^[0-9]+$"),
            )
            .group_by(TicketMessageOrmModel.ticket_id)
        )
        return {
            EntityId(ticket_id): str(int(max_id))
            for ticket_id, max_id in (await self._session.execute(stmt)).all()
            if max_id is not None
        }

    async def archived_discord_message_ids(self, ticket_id: EntityId, discord_ids: list[str]) -> set[str]:
        return await _archived_among(
            self._session, TicketMessageOrmModel, TicketMessageOrmModel.discord_message_id, ticket_id, discord_ids
        )

    async def add_idempotent(
        self, message: TicketMessage
    ) -> tuple[TicketMessage, bool]:
        if message.discord_message_id is None:
            await self.add(message)
            return message, True

        stmt = (
            pg_insert(TicketMessageOrmModel)
            .values(
                id=message.id,
                org_id=message.org_id,
                ticket_id=message.ticket_id,
                body=message.body,
                author_discord_user_id=message.author_discord_user_id,
                author_user_id=message.author_user_id,
                discord_message_id=message.discord_message_id,
                is_internal=message.is_internal,
                created_at=message.created_at,
            )
            .on_conflict_do_nothing(
                index_elements=[TicketMessageOrmModel.discord_message_id]
            )
            .returning(TicketMessageOrmModel.id)
        )
        inserted_id = (await self._session.execute(stmt)).scalar_one_or_none()
        if inserted_id is not None:
            return message, True

        existing = await self.get_by_discord_message_id(message.discord_message_id)
        if existing is None:  # Defensive: ON CONFLICT guarantees the row exists.
            raise RuntimeError("Conflicting Discord message could not be loaded")
        return existing, False


class SqlAlchemyTicketAttachmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def archived_discord_attachment_ids(self, ticket_id: EntityId, discord_ids: list[str]) -> set[str]:
        return await _archived_among(
            self._session, TicketAttachmentOrmModel, TicketAttachmentOrmModel.discord_attachment_id, ticket_id,
            discord_ids,
        )

    async def get_by_id(
        self, attachment_id: EntityId
    ) -> TicketAttachment | None:
        row = await self._session.get(TicketAttachmentOrmModel, attachment_id)
        return mappers.ticket_attachment_to_domain(row) if row else None

    async def get_by_discord_attachment_id(
        self, discord_attachment_id: str
    ) -> TicketAttachment | None:
        stmt = select(TicketAttachmentOrmModel).where(
            TicketAttachmentOrmModel.discord_attachment_id == discord_attachment_id
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.ticket_attachment_to_domain(row) if row else None

    async def list_for_ticket(
        self, *, org_id: OrgId, ticket_id: EntityId
    ) -> list[TicketAttachment]:
        stmt = (
            select(TicketAttachmentOrmModel)
            .where(
                TicketAttachmentOrmModel.org_id == org_id,
                TicketAttachmentOrmModel.ticket_id == ticket_id,
            )
            .order_by(
                TicketAttachmentOrmModel.created_at.asc(),
                TicketAttachmentOrmModel.id.asc(),
            )
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.ticket_attachment_to_domain(row) for row in rows]

    async def add(self, attachment: TicketAttachment) -> None:
        self._session.add(mappers.ticket_attachment_to_orm(attachment))

    async def delete(self, attachment_id: EntityId) -> None:
        row = await self._session.get(TicketAttachmentOrmModel, attachment_id)
        if row is not None:
            await self._session.delete(row)


class SqlAlchemyTicketAuditLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, record: TicketAuditLogRecord) -> None:
        self._session.add(mappers.audit_log_to_orm(record))

    async def list_for_ticket(
        self, org_id: OrgId, ticket_id: EntityId, *, actions: tuple[str, ...], limit: int = 500
    ) -> list[TicketAuditLogRecord]:
        """What happened to one ticket, oldest first: its own records and those of its orders."""
        audit = TicketAuditLogOrmModel
        order_ids = select(func.cast(OrderOrmModel.id, String)).where(
            OrderOrmModel.org_id == org_id, OrderOrmModel.ticket_id == ticket_id
        )
        stmt = (
            select(audit)
            .where(
                audit.org_id == org_id,
                audit.action.in_(actions),
                or_(
                    (audit.resource_type == "ticket") & (audit.resource_id == str(ticket_id)),
                    (audit.resource_type == "order") & audit.resource_id.in_(order_ids),
                ),
            )
            .order_by(audit.occurred_at.asc(), audit.id.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.audit_log_to_domain(r) for r in rows]

    async def list_for_org(
        self, org_id: OrgId, *, category: TicketAuditEventCategory | None = None, limit: int = 50
    ) -> list[TicketAuditLogRecord]:
        stmt = select(TicketAuditLogOrmModel).where(TicketAuditLogOrmModel.org_id == org_id)
        if category is not None:
            stmt = stmt.where(TicketAuditLogOrmModel.category == category.value)
        stmt = stmt.order_by(TicketAuditLogOrmModel.occurred_at.desc()).limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.audit_log_to_domain(r) for r in rows]


_ORDER_FIELDS = (
    "id", "org_id", "order_number", "ticket_id", "customer_discord_user_id", "title", "amount", "currency",
    "assignee_user_id", "notes", "created_by_user_id", "created_at", "updated_at",
    "paid_at", "commission_user_id", "commission_amount", "commission_currency",
    "amount_paid", "commission_rule_kind", "commission_rule_value",
)

_PAYMENT_FIELDS = (
    "id", "org_id", "order_id", "amount", "currency", "reference", "recorded_by_user_id", "recorded_at",
    "commission_user_id", "commission_amount", "commission_currency", "voided_at", "voided_by_user_id",
)


class SqlAlchemyOrderPaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _to_domain(row: OrderPaymentOrmModel) -> OrderPayment:
        return OrderPayment(
            **{name: getattr(row, name) for name in _PAYMENT_FIELDS},
            kind=PaymentKind(row.kind), method=PaymentMethod(row.method),
        )

    async def list_for_order(self, order_id) -> list[OrderPayment]:
        stmt = (
            select(OrderPaymentOrmModel)
            .where(OrderPaymentOrmModel.order_id == order_id)
            .order_by(OrderPaymentOrmModel.recorded_at, OrderPaymentOrmModel.id)
        )
        return [self._to_domain(r) for r in (await self._session.execute(stmt)).scalars().all()]

    async def add(self, entry: OrderPayment) -> None:
        self._session.add(OrderPaymentOrmModel(
            **{name: getattr(entry, name) for name in _PAYMENT_FIELDS}, kind=entry.kind.value, method=entry.method.value,
        ))

    async def void(self, entry: OrderPayment) -> None:
        row = await self._session.get(OrderPaymentOrmModel, entry.id)
        if row is not None:
            row.voided_at, row.voided_by_user_id = entry.voided_at, entry.voided_by_user_id

    async def commission_entries(self, *, org_id, start, end, user_id=None) -> list[tuple[OrderPayment, Order]]:
        """Entries recorded in [start, end) that earned or took back commission, with their order."""
        conditions = [
            OrderPaymentOrmModel.org_id == org_id, OrderPaymentOrmModel.recorded_at >= start,
            OrderPaymentOrmModel.recorded_at < end, OrderPaymentOrmModel.voided_at.is_(None),
            OrderPaymentOrmModel.commission_user_id.is_not(None),
        ]
        if user_id is not None:
            conditions.append(OrderPaymentOrmModel.commission_user_id == user_id)
        stmt = (
            select(OrderPaymentOrmModel, OrderOrmModel)
            .join(OrderOrmModel, OrderOrmModel.id == OrderPaymentOrmModel.order_id)
            .where(*conditions)
            .order_by(OrderPaymentOrmModel.recorded_at, OrderPaymentOrmModel.id)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(self._to_domain(p), SqlAlchemyOrderRepository._to_domain(o)) for p, o in rows]


class SqlAlchemyOrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _to_domain(row: OrderOrmModel) -> Order:
        return Order(
            id=row.id, org_id=row.org_id, order_number=row.order_number, ticket_id=row.ticket_id,
            customer_discord_user_id=row.customer_discord_user_id, title=row.title, amount=row.amount,
            currency=row.currency, payment_status=PaymentStatus(row.payment_status),
            fulfillment_status=FulfillmentStatus(row.fulfillment_status), assignee_user_id=row.assignee_user_id,
            notes=row.notes, created_by_user_id=row.created_by_user_id, created_at=row.created_at,
            updated_at=row.updated_at, paid_at=row.paid_at, commission_user_id=row.commission_user_id,
            commission_amount=row.commission_amount, commission_currency=row.commission_currency,
            amount_paid=row.amount_paid, commission_rule_kind=row.commission_rule_kind,
            commission_rule_value=row.commission_rule_value,
        )

    async def next_order_number(self, org_id) -> int:
        stmt = (
            pg_insert(OrderNumberSequenceOrmModel)
            .values(org_id=org_id, next_number=1)
            .on_conflict_do_update(
                index_elements=[OrderNumberSequenceOrmModel.org_id],
                set_={"next_number": OrderNumberSequenceOrmModel.next_number + 1},
            )
            .returning(OrderNumberSequenceOrmModel.next_number)
        )
        return (await self._session.execute(stmt)).scalar_one()

    async def get_by_id(self, order_id) -> Order | None:
        row = await self._session.get(OrderOrmModel, order_id)
        return self._to_domain(row) if row else None

    async def search(
        self, *, org_id, ticket_id=None, payment_status=None, fulfillment_status=None, assignee_user_id=None,
        page: int = 1, page_size: int = 20, customer_discord_user_id=None,
    ) -> tuple[list[Order], int]:
        conditions = [OrderOrmModel.org_id == org_id]
        if customer_discord_user_id is not None:
            conditions.append(OrderOrmModel.customer_discord_user_id == customer_discord_user_id)
        if ticket_id is not None:
            conditions.append(OrderOrmModel.ticket_id == ticket_id)
        if payment_status:
            conditions.append(OrderOrmModel.payment_status == payment_status)
        if fulfillment_status:
            conditions.append(OrderOrmModel.fulfillment_status == fulfillment_status)
        if assignee_user_id is not None:
            conditions.append(OrderOrmModel.assignee_user_id == assignee_user_id)
        total = (await self._session.execute(select(func.count()).select_from(OrderOrmModel).where(*conditions))).scalar_one()
        stmt = (
            select(OrderOrmModel).where(*conditions)
            .order_by(OrderOrmModel.order_number.desc())
            .offset((page - 1) * page_size).limit(page_size)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_domain(r) for r in rows], total

    async def add(self, order: Order) -> None:
        self._session.add(
            OrderOrmModel(
                **{name: getattr(order, name) for name in _ORDER_FIELDS},
                payment_status=order.payment_status.value, fulfillment_status=order.fulfillment_status.value,
            )
        )

    async def update(self, order: Order) -> None:
        row = await self._session.get(OrderOrmModel, order.id)
        if row is None:
            return
        for name in _ORDER_FIELDS:
            setattr(row, name, getattr(order, name))
        row.payment_status = order.payment_status.value
        row.fulfillment_status = order.fulfillment_status.value


class SqlAlchemyCommissionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _rule(row: CommissionRuleOrmModel) -> CommissionRule:
        return CommissionRule(
            org_id=row.org_id, user_id=row.user_id, kind=CommissionKind(row.kind), value=row.value,
            currency=row.currency, updated_by_user_id=row.updated_by_user_id, updated_at=row.updated_at,
        )

    async def get_rule(self, org_id, user_id) -> CommissionRule | None:
        row = await self._session.get(CommissionRuleOrmModel, (org_id, user_id))
        return self._rule(row) if row else None

    async def list_rules(self, org_id) -> list[CommissionRule]:
        stmt = select(CommissionRuleOrmModel).where(CommissionRuleOrmModel.org_id == org_id)
        return [self._rule(r) for r in (await self._session.execute(stmt)).scalars().all()]

    async def save_rule(self, rule: CommissionRule) -> None:
        row = await self._session.get(CommissionRuleOrmModel, (rule.org_id, rule.user_id))
        if row is None:
            self._session.add(CommissionRuleOrmModel(
                org_id=rule.org_id, user_id=rule.user_id, kind=rule.kind.value, value=rule.value,
                currency=rule.currency, updated_by_user_id=rule.updated_by_user_id, updated_at=rule.updated_at,
            ))
        else:
            row.kind, row.value, row.currency = rule.kind.value, rule.value, rule.currency
            row.updated_by_user_id, row.updated_at = rule.updated_by_user_id, rule.updated_at

    async def delete_rule(self, org_id, user_id) -> bool:
        row = await self._session.get(CommissionRuleOrmModel, (org_id, user_id))
        if row is None:
            return False
        await self._session.delete(row)
        return True

    async def list_approvals(self, org_id, month: str) -> dict:
        stmt = select(CommissionApprovalOrmModel).where(
            CommissionApprovalOrmModel.org_id == org_id, CommissionApprovalOrmModel.month == month
        )
        return {r.user_id: r for r in (await self._session.execute(stmt)).scalars().all()}

    async def approve(self, *, org_id, user_id, month: str, totals: dict, approved_by, approved_at) -> None:
        row = await self._session.get(CommissionApprovalOrmModel, (org_id, user_id, month))
        if row is None:
            self._session.add(CommissionApprovalOrmModel(
                org_id=org_id, user_id=user_id, month=month, totals=totals,
                approved_by_user_id=approved_by, approved_at=approved_at,
            ))
        else:
            row.totals, row.approved_by_user_id, row.approved_at = totals, approved_by, approved_at


class SqlAlchemyStaffingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _shift(r: ShiftOrmModel) -> Shift:
        return Shift(id=r.id, org_id=r.org_id, user_id=r.user_id, weekday=r.weekday, start_time=r.start_time,
                     end_time=r.end_time, created_by_user_id=r.created_by_user_id, created_at=r.created_at,
                     timezone=r.timezone)

    @staticmethod
    def _leave(r: LeaveRequestOrmModel) -> LeaveRequest:
        return LeaveRequest(id=r.id, org_id=r.org_id, user_id=r.user_id, start_date=r.start_date, end_date=r.end_date,
                            reason=r.reason, status=LeaveStatus(r.status), created_at=r.created_at,
                            decided_by_user_id=r.decided_by_user_id, decided_at=r.decided_at)

    async def auto_assign_enabled(self, org_id) -> bool:
        row = await self._session.get(StaffingSettingsOrmModel, org_id)
        return bool(row and row.auto_assign)

    async def set_auto_assign(self, *, org_id, enabled: bool, by_user_id, at) -> None:
        stmt = pg_insert(StaffingSettingsOrmModel).values(
            org_id=org_id, auto_assign=enabled, updated_by_user_id=by_user_id, updated_at=at,
        ).on_conflict_do_update(
            index_elements=[StaffingSettingsOrmModel.org_id],
            set_={"auto_assign": enabled, "updated_by_user_id": by_user_id, "updated_at": at},
        )
        await self._session.execute(stmt)

    async def orgs_with_auto_assign(self) -> list:
        stmt = select(StaffingSettingsOrmModel.org_id).where(StaffingSettingsOrmModel.auto_assign.is_(True))
        return list((await self._session.execute(stmt)).scalars().all())

    async def try_lock(self, key: str) -> bool:
        """A transaction-scoped advisory lock, so two API replicas never share out the same tickets."""
        result = await self._session.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        )
        return bool(result.scalar_one())

    async def list_shifts(self, org_id) -> list[Shift]:
        stmt = select(ShiftOrmModel).where(ShiftOrmModel.org_id == org_id).order_by(
            ShiftOrmModel.weekday, ShiftOrmModel.start_time)
        return [self._shift(r) for r in (await self._session.execute(stmt)).scalars().all()]

    async def get_shift(self, shift_id) -> Shift | None:
        r = await self._session.get(ShiftOrmModel, shift_id)
        return self._shift(r) if r else None

    async def add_shift(self, s: Shift) -> None:
        self._session.add(ShiftOrmModel(id=s.id, org_id=s.org_id, user_id=s.user_id, weekday=s.weekday,
                                        start_time=s.start_time, end_time=s.end_time,
                                        created_by_user_id=s.created_by_user_id, created_at=s.created_at,
                                        timezone=s.timezone))

    async def delete_shift(self, shift_id) -> None:
        r = await self._session.get(ShiftOrmModel, shift_id)
        if r is not None:
            await self._session.delete(r)

    async def list_leave(self, org_id, *, user_id=None) -> list[LeaveRequest]:
        conditions = [LeaveRequestOrmModel.org_id == org_id]
        if user_id is not None:
            conditions.append(LeaveRequestOrmModel.user_id == user_id)
        stmt = select(LeaveRequestOrmModel).where(*conditions).order_by(LeaveRequestOrmModel.start_date.desc())
        return [self._leave(r) for r in (await self._session.execute(stmt)).scalars().all()]

    async def get_leave(self, leave_id) -> LeaveRequest | None:
        r = await self._session.get(LeaveRequestOrmModel, leave_id)
        return self._leave(r) if r else None

    async def add_leave(self, l: LeaveRequest) -> None:
        self._session.add(LeaveRequestOrmModel(id=l.id, org_id=l.org_id, user_id=l.user_id, start_date=l.start_date,
                                               end_date=l.end_date, reason=l.reason, status=l.status.value,
                                               created_at=l.created_at))

    async def update_leave(self, l: LeaveRequest) -> None:
        r = await self._session.get(LeaveRequestOrmModel, l.id)
        if r is not None:
            r.status, r.decided_by_user_id, r.decided_at = l.status.value, l.decided_by_user_id, l.decided_at


class SqlAlchemyDiscordNameRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, org_id, names: dict[str, str], now) -> None:
        from sqlalchemy.dialects.postgresql import insert

        rows = [dict(org_id=org_id, discord_user_id=uid, display_name=name, updated_at=now)
                for uid, name in sorted(names.items())]
        stmt = insert(DiscordMemberNameOrmModel).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[DiscordMemberNameOrmModel.org_id, DiscordMemberNameOrmModel.discord_user_id],
            set_={"display_name": stmt.excluded.display_name, "updated_at": stmt.excluded.updated_at},
        )
        await self._session.execute(stmt)

    async def get_many(self, org_id, discord_user_ids: list[str]) -> dict[str, str]:
        stmt = select(DiscordMemberNameOrmModel).where(
            DiscordMemberNameOrmModel.org_id == org_id,
            DiscordMemberNameOrmModel.discord_user_id.in_(discord_user_ids),
        )
        return {r.discord_user_id: r.display_name for r in (await self._session.execute(stmt)).scalars().all()}


class SqlAlchemyTicketPanelRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, *, org_id, discord_guild_id: str, discord_channel_id: str, discord_message_id: str,
                     posted_by_discord_user_id: str | None, at: datetime) -> None:
        stmt = pg_insert(TicketPanelOrmModel).values(
            discord_message_id=discord_message_id, org_id=org_id, discord_guild_id=discord_guild_id,
            discord_channel_id=discord_channel_id, posted_by_discord_user_id=posted_by_discord_user_id,
            posted_at=at,
        ).on_conflict_do_nothing(index_elements=[TicketPanelOrmModel.discord_message_id])
        await self._session.execute(stmt)

    async def list_for_org(self, org_id, *, limit: int = 50) -> list[TicketPanelOrmModel]:
        stmt = (
            select(TicketPanelOrmModel).where(TicketPanelOrmModel.org_id == org_id)
            .order_by(TicketPanelOrmModel.posted_at.desc()).limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())


class SqlAlchemyOpsRepository:
    """Bot heartbeats, delivery backlog figures and the owners' alerts."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def beat(self, *, discord_guild_id: str, org_id, at: datetime) -> None:
        stmt = pg_insert(BotHeartbeatOrmModel).values(
            discord_guild_id=discord_guild_id, org_id=org_id, last_seen_at=at,
        ).on_conflict_do_update(
            index_elements=[BotHeartbeatOrmModel.discord_guild_id], set_={"org_id": org_id, "last_seen_at": at},
        )
        await self._session.execute(stmt)

    async def bot_last_seen(self, org_id) -> datetime | None:
        stmt = select(func.max(BotHeartbeatOrmModel.last_seen_at)).where(BotHeartbeatOrmModel.org_id == org_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def orgs_with_a_bot(self) -> list:
        return list((await self._session.execute(select(BotHeartbeatOrmModel.org_id).distinct())).scalars().all())

    async def delivery_backlog(self, org_id, *, since: datetime) -> tuple[int, datetime | None, int]:
        """(replies waiting, when the oldest was written, replies failed since `since`)."""
        message = TicketMessageOrmModel
        waiting = (await self._session.execute(
            select(func.count(), func.min(message.created_at))
            .where(message.org_id == org_id, message.delivery_status == "pending")
        )).one()
        failed = (await self._session.execute(
            select(func.count()).where(message.org_id == org_id, message.delivery_status == "failed",
                                       message.created_at >= since)
        )).scalar_one()
        return int(waiting[0]), waiting[1], int(failed)

    async def open_alerts(self, org_id) -> dict[str, datetime]:
        rows = (await self._session.execute(
            select(OpsAlertOrmModel).where(OpsAlertOrmModel.org_id == org_id, OpsAlertOrmModel.closed_at.is_(None))
        )).scalars().all()
        return {r.kind: r.opened_at for r in rows}

    async def open_alert(self, *, org_id, kind: str, at: datetime) -> bool:
        """Open an alert; False if one of this kind is already open (another replica got there)."""
        stmt = pg_insert(OpsAlertOrmModel).values(
            id=uuid.uuid4(), org_id=org_id, kind=kind, opened_at=at,
        ).on_conflict_do_nothing(index_elements=[OpsAlertOrmModel.org_id, OpsAlertOrmModel.kind],
                                 index_where=OpsAlertOrmModel.closed_at.is_(None))
        return (await self._session.execute(stmt)).rowcount == 1

    async def record_server_error(self, *, org_id, at: datetime, method: str, route: str, error_type: str,
                                  correlation_id: str | None) -> None:
        self._session.add(ServerErrorOrmModel(
            id=uuid.uuid4(), org_id=org_id, occurred_at=at, method=method[:10], route=route[:300],
            error_type=error_type[:200], correlation_id=(correlation_id or None) and correlation_id[:100],
        ))

    async def server_errors_since(self, org_id, since: datetime) -> int:
        return int((await self._session.execute(
            select(func.count()).where(ServerErrorOrmModel.org_id == org_id, ServerErrorOrmModel.occurred_at >= since)
        )).scalar_one())

    async def orgs_with_server_errors(self, since: datetime) -> list:
        return list((await self._session.execute(
            select(ServerErrorOrmModel.org_id).distinct()
            .where(ServerErrorOrmModel.org_id.is_not(None), ServerErrorOrmModel.occurred_at >= since)
        )).scalars().all())

    async def orgs_with_open_alerts(self) -> list:
        return list((await self._session.execute(
            select(OpsAlertOrmModel.org_id).distinct().where(OpsAlertOrmModel.closed_at.is_(None))
        )).scalars().all())

    async def prune_server_errors(self, before: datetime) -> int:
        from sqlalchemy import delete

        result = await self._session.execute(delete(ServerErrorOrmModel).where(ServerErrorOrmModel.occurred_at < before))
        return result.rowcount or 0

    async def close_alert(self, *, org_id, kind: str, at: datetime) -> bool:
        result = await self._session.execute(
            update(OpsAlertOrmModel)
            .where(OpsAlertOrmModel.org_id == org_id, OpsAlertOrmModel.kind == kind, OpsAlertOrmModel.closed_at.is_(None))
            .values(closed_at=at)
        )
        return result.rowcount == 1


class SqlAlchemyReportQueries:
    """Aggregates for the monthly report (read-only)."""

    _ACTIVE = ("open", "claimed", "resolved")

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _history(org_id, action: str, start, end):
        """One row per `action` ("ticket_closed" / "ticket_resolved") recorded in [start, end):
        the ticket, who did it (Discord id from the record, website user as its actor), when,
        and when the ticket was opened."""
        a, t = TicketAuditLogOrmModel, TicketOrmModel
        who = "closed_by_discord_user_id" if action == "ticket_closed" else "resolved_by_discord_user_id"
        return (
            select(
                t.id.label("ticket_id"),
                a.metadata_[who].astext.label("discord_user_id"),
                a.actor_user_id.label("user_id"),
                a.occurred_at.label("occurred_at"),
                t.created_at.label("created_at"),
            )
            .join(t, (t.org_id == a.org_id) & (cast(a.resource_id, PG_UUID_TYPE(as_uuid=True)) == t.id))
            .where(a.org_id == org_id, a.resource_type == "ticket", a.action == action,
                   a.occurred_at >= start, a.occurred_at < end)
        )

    async def ticket_totals(self, *, org_id, start, end):
        from app.ticket_system.application.reports import TicketTotals

        t = TicketOrmModel
        opened = await self._session.scalar(
            select(func.count()).where(t.org_id == org_id, t.created_at >= start, t.created_at < end))
        closures = self._history(org_id, "ticket_closed", start, end).subquery()
        closed = await self._session.scalar(select(func.count(func.distinct(closures.c.ticket_id))))
        open_now = await self._session.scalar(
            select(func.count()).where(t.org_id == org_id, t.status.in_(self._ACTIVE)))
        return TicketTotals(opened=opened or 0, closed=closed or 0, open_now=open_now or 0)

    async def staff_activity(self, *, org_id, start, end):
        from app.ticket_system.application.reports import StaffActivity

        t = TicketOrmModel
        people: dict[tuple, dict] = {}

        def entry(discord_id, user_id) -> dict:
            return people.setdefault((discord_id, user_id), {"discord_user_id": discord_id, "user_id": user_id})

        # Closures and resolutions come from the ticket history, so a ticket closed this month
        # and reopened later still counts for whoever closed it.
        closures = self._history(org_id, "ticket_closed", start, end).subquery()
        hours = func.avg(func.extract("epoch", closures.c.occurred_at - closures.c.created_at)) / 3600.0
        rows = await self._session.execute(
            select(closures.c.discord_user_id, closures.c.user_id, func.count(func.distinct(closures.c.ticket_id)), hours)
            .group_by(closures.c.discord_user_id, closures.c.user_id))
        for discord_id, user_id, count, avg_hours in rows:
            e = entry(discord_id, user_id)
            e["closed"], e["avg_hours_to_close"] = count, (round(float(avg_hours), 1) if avg_hours is not None else None)
        resolutions = self._history(org_id, "ticket_resolved", start, end).subquery()
        rows = await self._session.execute(
            select(resolutions.c.discord_user_id, resolutions.c.user_id, func.count(func.distinct(resolutions.c.ticket_id)))
            .group_by(resolutions.c.discord_user_id, resolutions.c.user_id))
        for discord_id, user_id, count in rows:
            entry(discord_id, user_id)["resolved"] = count
        rows = await self._session.execute(
            select(t.claimed_by_discord_user_id, t.claimed_by_user_id, func.count())
            .where(t.org_id == org_id, t.status.in_(self._ACTIVE),
                   (t.claimed_by_discord_user_id.is_not(None)) | (t.claimed_by_user_id.is_not(None)))
            .group_by(t.claimed_by_discord_user_id, t.claimed_by_user_id))
        for discord_id, user_id, count in rows:
            entry(discord_id, user_id)["open_now"] = count
        people.pop((None, None), None)
        result = [StaffActivity(**fields) for fields in people.values()]
        return sorted(result, key=lambda s: (-s.closed, -s.resolved, -s.open_now))

    async def revenue(self, *, org_id, start, end):
        """Payments and refunds recorded in [start, end) (voided ones left out), by currency."""
        from app.ticket_system.application.reports import RevenueLine

        p = OrderPaymentOrmModel
        rows = await self._session.execute(
            select(p.currency, p.kind, func.count(), func.coalesce(func.sum(p.amount), 0))
            .where(p.org_id == org_id, p.recorded_at >= start, p.recorded_at < end, p.voided_at.is_(None))
            .group_by(p.currency, p.kind))
        by_currency: dict[str, dict] = {}
        for currency, kind, count, total in rows:
            line = by_currency.setdefault(currency, {"payments": 0, "received": Decimal("0.00"),
                                                     "refunds": 0, "refunded": Decimal("0.00")})
            if kind == "payment":
                line["payments"], line["received"] = count, Decimal(total)
            else:
                line["refunds"], line["refunded"] = count, Decimal(total)
        return [RevenueLine(currency=c, **v) for c, v in sorted(by_currency.items())]


class SqlAlchemyCustomerQueries:
    """Customers = Discord users who opened a ticket or have an order in the organization."""

    _SUMMARY = """
        WITH seen AS (
            SELECT opener_discord_user_id AS discord_user_id, created_at
            FROM ticket_system.tickets WHERE org_id = :org AND opener_discord_user_id IS NOT NULL
            UNION ALL
            SELECT customer_discord_user_id, created_at
            FROM ticket_system.orders WHERE org_id = :org AND customer_discord_user_id IS NOT NULL
        ), people AS (
            SELECT discord_user_id, min(created_at) AS first_seen_at, max(created_at) AS last_seen_at
            FROM seen GROUP BY discord_user_id
        )
        SELECT p.discord_user_id, n.display_name, p.first_seen_at, p.last_seen_at,
               (SELECT count(*) FROM ticket_system.tickets t
                 WHERE t.org_id = :org AND t.opener_discord_user_id = p.discord_user_id) AS tickets,
               (SELECT count(*) FROM ticket_system.tickets t
                 WHERE t.org_id = :org AND t.opener_discord_user_id = p.discord_user_id
                   AND t.status IN ('open', 'claimed', 'resolved')) AS open_tickets,
               (SELECT count(*) FROM ticket_system.orders o
                 WHERE o.org_id = :org AND o.customer_discord_user_id = p.discord_user_id) AS orders
        FROM people p
        LEFT JOIN ticket_system.discord_member_names n
               ON n.org_id = :org AND n.discord_user_id = p.discord_user_id
        WHERE {where}
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, *, org_id, search, offset, limit):
        where, params = "TRUE", {"org": org_id}
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where = "(p.discord_user_id = :exact OR n.display_name ILIKE :like ESCAPE '\\')"
            params |= {"exact": search, "like": f"%{escaped}%"}
        base = self._SUMMARY.format(where=where)
        total = (await self._session.execute(text(f"SELECT count(*) FROM ({base}) AS c"), params)).scalar_one()
        rows = (await self._session.execute(
            text(f"{base} ORDER BY p.last_seen_at DESC, p.discord_user_id LIMIT :limit OFFSET :offset"),
            params | {"limit": limit, "offset": offset},
        )).all()
        return await self._with_paid(org_id, rows), total

    async def get(self, *, org_id, discord_user_id):
        rows = (await self._session.execute(
            text(self._SUMMARY.format(where="p.discord_user_id = :who")), {"org": org_id, "who": discord_user_id},
        )).all()
        found = await self._with_paid(org_id, rows)
        return found[0] if found else None

    async def _with_paid(self, org_id, rows):
        from app.ticket_system.application.customers import CustomerSummary

        ids = [row.discord_user_id for row in rows]
        paid: dict[str, dict[str, Decimal]] = {}
        if ids:
            p, o = OrderPaymentOrmModel, OrderOrmModel
            signed = case((p.kind == "payment", p.amount), else_=-p.amount)
            totals = await self._session.execute(
                select(o.customer_discord_user_id, p.currency, func.sum(signed))
                .join(o, o.id == p.order_id)
                .where(p.org_id == org_id, o.org_id == org_id, p.voided_at.is_(None),
                       o.customer_discord_user_id.in_(ids))
                .group_by(o.customer_discord_user_id, p.currency))
            for who, currency, amount in totals:
                paid.setdefault(who, {})[currency] = Decimal(amount).quantize(Decimal("0.01"))
        return [
            CustomerSummary(
                discord_user_id=row.discord_user_id, display_name=row.display_name, tickets=row.tickets,
                open_tickets=row.open_tickets, orders=row.orders, paid=dict(sorted(paid.get(row.discord_user_id, {}).items())),
                first_seen_at=row.first_seen_at, last_seen_at=row.last_seen_at,
            )
            for row in rows
        ]
