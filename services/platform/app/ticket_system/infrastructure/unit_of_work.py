"""Unit of Work for the `ticket_system` schema — one AsyncSession per
request/command, one commit, identical shape to every other context's
UnitOfWork."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ticket_system.infrastructure.outbox import SqlAlchemyOutboxWriter
from app.ticket_system.infrastructure.repositories import (
    SqlAlchemyCommissionRepository,
    SqlAlchemyOrderPaymentRepository,
    SqlAlchemyOrderRepository,
    SqlAlchemyOpsRepository,
    SqlAlchemyCustomerQueries,
    SqlAlchemyReportQueries,
    SqlAlchemyTicketPanelRepository,
    SqlAlchemyStaffingRepository,
    SqlAlchemyDiscordNameRepository,
    SqlAlchemyTicketAttachmentRepository,
    SqlAlchemyTicketAuditLogRepository,
    SqlAlchemyTicketCategoryRepository,
    SqlAlchemyTicketMessageRepository,
    SqlAlchemyTicketRepository,
)


class TicketUnitOfWork:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self.session: AsyncSession | None = None
        self.tickets: SqlAlchemyTicketRepository | None = None
        self.orders: SqlAlchemyOrderRepository | None = None
        self.order_payments: SqlAlchemyOrderPaymentRepository | None = None
        self.commissions: SqlAlchemyCommissionRepository | None = None
        self.staffing: SqlAlchemyStaffingRepository | None = None
        self.ops: SqlAlchemyOpsRepository | None = None
        self.reports: SqlAlchemyReportQueries | None = None
        self.customers: SqlAlchemyCustomerQueries | None = None
        self.ticket_panels: SqlAlchemyTicketPanelRepository | None = None
        self.discord_names: SqlAlchemyDiscordNameRepository | None = None
        self.ticket_categories: SqlAlchemyTicketCategoryRepository | None = None
        self.ticket_messages: SqlAlchemyTicketMessageRepository | None = None
        self.audit_logs: SqlAlchemyTicketAuditLogRepository | None = None
        self.ticket_attachments: SqlAlchemyTicketAttachmentRepository | None = None
        self.outbox: SqlAlchemyOutboxWriter | None = None

    async def __aenter__(self) -> TicketUnitOfWork:
        self.session = self._session_factory()
        self.tickets = SqlAlchemyTicketRepository(self.session)
        self.orders = SqlAlchemyOrderRepository(self.session)
        self.order_payments = SqlAlchemyOrderPaymentRepository(self.session)
        self.commissions = SqlAlchemyCommissionRepository(self.session)
        self.staffing = SqlAlchemyStaffingRepository(self.session)
        self.ops = SqlAlchemyOpsRepository(self.session)
        self.reports = SqlAlchemyReportQueries(self.session)
        self.customers = SqlAlchemyCustomerQueries(self.session)
        self.ticket_panels = SqlAlchemyTicketPanelRepository(self.session)
        self.discord_names = SqlAlchemyDiscordNameRepository(self.session)
        self.ticket_categories = SqlAlchemyTicketCategoryRepository(self.session)
        self.ticket_messages = SqlAlchemyTicketMessageRepository(self.session)
        self.audit_logs = SqlAlchemyTicketAuditLogRepository(self.session)
        self.ticket_attachments = SqlAlchemyTicketAttachmentRepository(self.session)
        self.outbox = SqlAlchemyOutboxWriter(self.session, event_type="ticket_system.integration_event")
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        assert self.session is not None
        if exc_type is not None:
            await self.session.rollback()
        await self.session.close()

    async def commit(self) -> None:
        assert self.session is not None
        await self.session.commit()

    async def rollback(self) -> None:
        assert self.session is not None
        await self.session.rollback()
