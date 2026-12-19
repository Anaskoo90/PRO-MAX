"""Commission rules, monthly statements and their approval. Calculation and record only.

Managing rules and approving statements needs organization:update (owners and admins).
Anyone who can read tickets sees their own rule and statement; managers see everyone's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.commissions import (
    CommissionRule,
    CommissionMemberNotFoundError,
    CommissionRuleNotFoundError,
    InvalidCommissionError,
    parse_month,
)
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError


@dataclass(frozen=True, slots=True)
class CommissionRuleDTO:
    user_id: UUID
    kind: str
    value: Decimal
    currency: str | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StatementLine:
    """One payment or refund in the month and the commission it added or took back."""

    order_id: UUID
    order_number: int
    title: str
    amount: Decimal  # the money of this entry (a refund's amount is shown as given back)
    currency: str
    commission_amount: Decimal  # negative for a refund
    commission_currency: str
    paid_at: datetime  # when this entry was recorded
    refunded: bool  # this entry is a refund
    order_amount: Decimal | None = None
    method: str | None = None


@dataclass
class Statement:
    user_id: UUID
    lines: list[StatementLine] = field(default_factory=list)
    totals: dict[str, Decimal] = field(default_factory=dict)  # currency -> commission earned, after refunds
    sales: dict[str, Decimal] = field(default_factory=dict)  # currency -> money received, after refunds
    refunded: dict[str, Decimal] = field(default_factory=dict)  # currency -> commission taken back by refunds
    approved_at: datetime | None = None
    approved_by_user_id: UUID | None = None
    approved_totals: dict[str, str] | None = None

    @property
    def changed_since_approval(self) -> bool:
        return self.approved_totals is not None and self.approved_totals != _as_text(self.totals)


def _as_text(totals: dict[str, Decimal]) -> dict[str, str]:
    return {k: f"{v:.2f}" for k, v in sorted(totals.items())}


def _rule_dto(rule: CommissionRule) -> CommissionRuleDTO:
    return CommissionRuleDTO(user_id=rule.user_id, kind=rule.kind.value, value=rule.value, currency=rule.currency,
                             updated_at=rule.updated_at)


class CommissionService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort) -> None:
        self._uow_factory = uow_factory
        self._permission_checker = permission_checker
        self._tickets = TicketAuthorization(permission_checker=permission_checker)

    async def _is_manager(self, *, org_id: OrgId, user_id: UserId) -> bool:
        return await self._permission_checker.has_permission(
            user_id=user_id, org_id=org_id, resource="organization", action="update"
        )

    async def _assert_manager(self, *, org_id: OrgId, user_id: UserId) -> None:
        if not await self._is_manager(org_id=org_id, user_id=user_id):
            raise InsufficientTicketPermissionError("organization:update")

    async def list_rules(self, *, org_id: OrgId, actor_user_id: UserId) -> list[CommissionRuleDTO]:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        manager = await self._is_manager(org_id=org_id, user_id=actor_user_id)
        async with self._uow_factory() as uow:
            rules = await uow.commissions.list_rules(org_id)
        return [_rule_dto(r) for r in rules if manager or r.user_id == actor_user_id]

    async def set_rule(
        self, *, org_id: OrgId, actor_user_id: UserId, user_id: UUID, kind: str, value, currency: str | None
    ) -> CommissionRuleDTO:
        await self._assert_manager(org_id=org_id, user_id=actor_user_id)
        if not await self._permission_checker.has_permission(user_id=user_id, org_id=org_id, resource="ticket", action="read"):
            raise CommissionMemberNotFoundError(user_id)  # not an active member here: "not found"
        rule = CommissionRule.create(org_id=org_id, user_id=user_id, kind=kind, value=value, currency=currency,
                                     updated_by_user_id=actor_user_id)
        async with self._uow_factory() as uow:
            await uow.commissions.save_rule(rule)
            await uow.audit_logs.add(TicketAuditLogRecord.create(
                org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="commission_rule_set",
                actor_user_id=actor_user_id, resource_type="commission_rule", resource_id=str(user_id),
                metadata={"kind": rule.kind.value, "value": f"{rule.value:.2f}", "currency": rule.currency},
            ))
            await uow.commit()
        return _rule_dto(rule)

    async def delete_rule(self, *, org_id: OrgId, actor_user_id: UserId, user_id: UUID) -> None:
        await self._assert_manager(org_id=org_id, user_id=actor_user_id)
        async with self._uow_factory() as uow:
            if not await uow.commissions.delete_rule(org_id, user_id):
                raise CommissionRuleNotFoundError(user_id)
            await uow.audit_logs.add(TicketAuditLogRecord.create(
                org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="commission_rule_removed",
                actor_user_id=actor_user_id, resource_type="commission_rule", resource_id=str(user_id),
            ))
            await uow.commit()

    async def statements(self, *, org_id: OrgId, actor_user_id: UserId, month: str) -> list[Statement]:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        start, end = parse_month(month)
        manager = await self._is_manager(org_id=org_id, user_id=actor_user_id)
        async with self._uow_factory() as uow:
            # Payments and refunds recorded this month: a refund counts in the month it happens,
            # so an approved earlier month stays as it was.
            entries = await uow.order_payments.commission_entries(
                org_id=org_id, start=start, end=end, user_id=None if manager else actor_user_id
            )
            approvals = await uow.commissions.list_approvals(org_id, month)
        by_user: dict[UUID, Statement] = {}
        for entry, order in entries:
            st = by_user.setdefault(entry.commission_user_id, Statement(user_id=entry.commission_user_id))
            refund = entry.kind.value == "refund"
            commission = entry.commission_amount or Decimal("0.00")
            ccy = entry.commission_currency or entry.currency
            st.lines.append(StatementLine(
                order_id=order.id, order_number=order.order_number, title=order.title, amount=entry.amount,
                currency=entry.currency, commission_amount=commission, commission_currency=ccy,
                paid_at=entry.recorded_at, refunded=refund, order_amount=order.amount, method=entry.method.value,
            ))
            st.totals[ccy] = st.totals.get(ccy, Decimal(0)) + commission
            st.sales[entry.currency] = st.sales.get(entry.currency, Decimal(0)) + entry.signed
            if refund:
                st.refunded[ccy] = st.refunded.get(ccy, Decimal(0)) - commission
        for user_id, approval in approvals.items():
            if not manager and user_id != actor_user_id:
                continue
            st = by_user.setdefault(user_id, Statement(user_id=user_id))
            st.approved_at, st.approved_by_user_id = approval.approved_at, approval.approved_by_user_id
            st.approved_totals = dict(approval.totals)
        return sorted(by_user.values(), key=lambda s: str(s.user_id))

    async def approve(self, *, org_id: OrgId, actor_user_id: UserId, user_id: UUID, month: str) -> Statement:
        await self._assert_manager(org_id=org_id, user_id=actor_user_id)
        statements = await self.statements(org_id=org_id, actor_user_id=actor_user_id, month=month)
        statement = next((s for s in statements if s.user_id == user_id), Statement(user_id=user_id))
        now = utcnow()
        async with self._uow_factory() as uow:
            await uow.commissions.approve(org_id=org_id, user_id=user_id, month=month, totals=_as_text(statement.totals),
                                          approved_by=actor_user_id, approved_at=now)
            await uow.audit_logs.add(TicketAuditLogRecord.create(
                org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="commission_statement_approved",
                actor_user_id=actor_user_id, resource_type="commission_statement", resource_id=f"{user_id}:{month}",
                metadata={"month": month, "totals": _as_text(statement.totals)},
            ))
            await uow.commit()
        statement.approved_at, statement.approved_by_user_id = now, actor_user_id
        statement.approved_totals = _as_text(statement.totals)
        return statement
