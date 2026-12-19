"""Monthly reports for managers: how the support team performed, what came in, what is owed.

Figures only: built from tickets, the payments ledger and commission statements already recorded.
Money is counted in the month each payment or refund was recorded (the same months as the
commission statements), not when the order was made. Staff are
identified by their Discord user ID and/or GuildDesk user ID; the web app shows their names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.application.commissions import CommissionService
from app.ticket_system.domain.commissions import parse_month
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError


@dataclass(frozen=True, slots=True)
class StaffActivity:
    discord_user_id: str | None
    user_id: UUID | None
    closed: int = 0
    resolved: int = 0
    open_now: int = 0
    avg_hours_to_close: float | None = None


@dataclass(frozen=True, slots=True)
class TicketTotals:
    opened: int
    closed: int
    open_now: int


@dataclass(frozen=True, slots=True)
class RevenueLine:
    """One currency's money in the month: payments received, refunds given, and what is left."""

    currency: str
    payments: int
    received: Decimal
    refunds: int
    refunded: Decimal

    @property
    def net(self) -> Decimal:
        return self.received - self.refunded


@dataclass(frozen=True, slots=True)
class CommissionDue:
    user_id: UUID
    totals: dict[str, Decimal]
    approved: bool


@dataclass(frozen=True, slots=True)
class MonthlyReport:
    month: str
    tickets: TicketTotals
    staff: list[StaffActivity] = field(default_factory=list)
    revenue: list[RevenueLine] = field(default_factory=list)
    commissions: list[CommissionDue] = field(default_factory=list)


class ReportQueriesPort(Protocol):
    async def ticket_totals(self, *, org_id: OrgId, start: datetime, end: datetime) -> TicketTotals: ...
    async def staff_activity(self, *, org_id: OrgId, start: datetime, end: datetime) -> list[StaffActivity]: ...
    async def revenue(self, *, org_id: OrgId, start: datetime, end: datetime) -> list[RevenueLine]: ...


class ReportService:
    """Managers only (organization:update), like approving commission statements."""

    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort, commissions: CommissionService) -> None:
        self._uow_factory = uow_factory
        self._checker = permission_checker
        self._commissions = commissions

    async def monthly(self, *, org_id: OrgId, actor_user_id: UserId, month: str) -> MonthlyReport:
        if not await self._checker.has_permission(user_id=actor_user_id, org_id=org_id, resource="organization",
                                                  action="update"):
            raise InsufficientTicketPermissionError("organization:update")
        start, end = parse_month(month)
        async with self._uow_factory() as uow:
            tickets = await uow.reports.ticket_totals(org_id=org_id, start=start, end=end)
            staff = await uow.reports.staff_activity(org_id=org_id, start=start, end=end)
            revenue = await uow.reports.revenue(org_id=org_id, start=start, end=end)
        statements = await self._commissions.statements(org_id=org_id, actor_user_id=actor_user_id, month=month)
        commissions = [
            CommissionDue(user_id=s.user_id, totals=dict(s.totals), approved=s.approved_at is not None)
            for s in statements if s.totals or s.approved_at is not None
        ]
        return MonthlyReport(month=month, tickets=tickets, staff=staff, revenue=revenue, commissions=commissions)
