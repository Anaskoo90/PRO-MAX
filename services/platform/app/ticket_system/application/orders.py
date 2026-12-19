"""Orders service: create, search, read and update a store's orders.

Permissions reuse the ticket permissions every member has: ticket:read to see orders,
ticket:update to create or change them and record payments and refunds. Voiding a recorded
payment or refund (also by setting a paid order back to "pending") needs organization:update. The assignee must be someone who can read tickets
in the same organization. An order or ticket of another organization is "not found".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError, TicketNotFoundError
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.domain.orders import (
    InvalidOrderError,
    Order,
    OrderNotFoundError,
    OrderPayment,
    OrderPaymentNotFoundError,
    PaymentKind,
    PaymentStatus,
    ledger_totals,
)

_UNSET = object()


@dataclass(frozen=True, slots=True)
class OrderDTO:
    id: UUID
    order_number: int
    ticket_id: UUID | None
    customer_discord_user_id: str | None
    title: str
    amount: Decimal
    currency: str
    payment_status: str
    fulfillment_status: str
    assignee_user_id: UUID | None
    notes: str
    created_by_user_id: UUID
    created_at: datetime
    updated_at: datetime
    paid_at: datetime | None = None
    commission_user_id: UUID | None = None
    commission_amount: Decimal | None = None
    commission_currency: str | None = None
    amount_paid: Decimal = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class OrderPaymentDTO:
    id: UUID
    order_id: UUID
    kind: str
    amount: Decimal
    currency: str
    method: str
    reference: str | None
    recorded_by_user_id: UUID
    recorded_at: datetime
    commission_amount: Decimal | None
    commission_currency: str | None
    voided_at: datetime | None


def _payment_dto(entry: OrderPayment) -> OrderPaymentDTO:
    return OrderPaymentDTO(
        id=entry.id, order_id=entry.order_id, kind=entry.kind.value, amount=entry.amount, currency=entry.currency,
        method=entry.method.value, reference=entry.reference, recorded_by_user_id=entry.recorded_by_user_id,
        recorded_at=entry.recorded_at, commission_amount=entry.commission_amount,
        commission_currency=entry.commission_currency, voided_at=entry.voided_at,
    )


def _to_dto(order: Order) -> OrderDTO:
    return OrderDTO(
        id=order.id, order_number=order.order_number, ticket_id=order.ticket_id,
        customer_discord_user_id=order.customer_discord_user_id, title=order.title, amount=order.amount,
        currency=order.currency, payment_status=order.payment_status.value,
        fulfillment_status=order.fulfillment_status.value, assignee_user_id=order.assignee_user_id,
        notes=order.notes, created_by_user_id=order.created_by_user_id, created_at=order.created_at,
        updated_at=order.updated_at, paid_at=order.paid_at, commission_user_id=order.commission_user_id,
        commission_amount=order.commission_amount, commission_currency=order.commission_currency,
        amount_paid=order.amount_paid,
    )


class OrderService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort) -> None:
        self._uow_factory = uow_factory
        self._permission_checker = permission_checker
        self._authorization = TicketAuthorization(permission_checker=permission_checker)

    async def _ticket_customer(self, uow, *, org_id: OrgId, ticket_id: UUID | None) -> str | None:
        if ticket_id is None:
            return None
        ticket = await uow.tickets.get_by_id(ticket_id)
        if ticket is None or ticket.org_id != org_id:
            raise TicketNotFoundError(ticket_id)
        return ticket.opener_discord_user_id

    async def _assert_assignee(self, *, org_id: OrgId, user_id: UUID | None) -> None:
        if user_id is None:
            return
        if not await self._permission_checker.has_permission(
            user_id=user_id, org_id=org_id, resource="ticket", action="read"
        ):
            raise InvalidOrderError("The assignee must be an active member of this organization")

    async def create(
        self, *, org_id: OrgId, actor_user_id: UserId, title: str, amount: Decimal | str, currency: str,
        ticket_id: UUID | None = None, assignee_user_id: UUID | None = None, notes: str = "",
    ) -> OrderDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="update")
        await self._assert_assignee(org_id=org_id, user_id=assignee_user_id)
        async with self._uow_factory() as uow:
            customer = await self._ticket_customer(uow, org_id=org_id, ticket_id=ticket_id)
            # Validate before allocating a number, so a refused order does not burn one.
            Order.create(
                org_id=org_id, order_number=0, title=title, amount=amount, currency=currency,
                created_by_user_id=actor_user_id, notes=notes,
            )
            number = await uow.orders.next_order_number(org_id)
            order = Order.create(
                org_id=org_id, order_number=number, title=title, amount=amount, currency=currency,
                created_by_user_id=actor_user_id, ticket_id=ticket_id, assignee_user_id=assignee_user_id,
                notes=notes, customer_discord_user_id=customer,
            )
            await uow.orders.add(order)
            await uow.audit_logs.add(
                TicketAuditLogRecord.create(
                    org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="order_created",
                    actor_user_id=actor_user_id, resource_type="order", resource_id=str(order.id),
                    metadata={"order_number": number, "ticket_id": str(ticket_id) if ticket_id else None},
                )
            )
            await uow.commit()
            return _to_dto(order)

    async def get(self, *, org_id: OrgId, actor_user_id: UserId, order_id: UUID) -> OrderDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            order = await uow.orders.get_by_id(order_id)
            if order is None or order.org_id != org_id:
                raise OrderNotFoundError(order_id)
            return _to_dto(order)

    async def search(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: UUID | None = None,
        payment_status: str | None = None, fulfillment_status: str | None = None,
        assignee_user_id: UUID | None = None, page: int = 1, page_size: int = 20,
        customer_discord_user_id: str | None = None,
    ) -> tuple[list[OrderDTO], int]:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            orders, total = await uow.orders.search(
                org_id=org_id, ticket_id=ticket_id, payment_status=payment_status,
                fulfillment_status=fulfillment_status, assignee_user_id=assignee_user_id,
                page=page, page_size=page_size, customer_discord_user_id=customer_discord_user_id,
            )
            return [_to_dto(o) for o in orders], total

    async def update(
        self, *, org_id: OrgId, actor_user_id: UserId, order_id: UUID, title: str | None = None,
        amount: Decimal | str | None = None, currency: str | None = None, payment_status: str | None = None,
        fulfillment_status: str | None = None, notes: str | None = None,
        assignee_user_id: object = _UNSET, ticket_id: object = _UNSET,
    ) -> OrderDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="update")
        if assignee_user_id is not _UNSET:
            await self._assert_assignee(org_id=org_id, user_id=assignee_user_id)  # type: ignore[arg-type]
        async with self._uow_factory() as uow:
            order = await uow.orders.get_by_id(order_id)
            if order is None or order.org_id != org_id:
                raise OrderNotFoundError(order_id)
            order.changes.clear()  # count only this request's changes
            if title is not None:
                order.rename(title)
            entries = await uow.order_payments.list_for_order(order.id)
            if currency is not None and currency.strip().upper() != order.currency and any(
                e.voided_at is None for e in entries
            ):
                raise InvalidOrderError("Payments are recorded in this currency: void them to change it")
            order.set_price(amount=amount, currency=currency)
            if "amount" in order.changes:
                paid, any_refund, any_payment = ledger_totals(entries)
                order.settle(paid=paid, any_refund=any_refund, any_payment=any_payment)
            if payment_status is not None:
                await self._apply_status(uow, order, entries, payment_status, actor_user_id)
            if fulfillment_status is not None:
                order.set_fulfillment_status(fulfillment_status)
            if notes is not None:
                order.set_notes(notes)
            if assignee_user_id is not _UNSET:
                order.assign(assignee_user_id)  # type: ignore[arg-type]
            if ticket_id is not _UNSET:
                customer = await self._ticket_customer(uow, org_id=org_id, ticket_id=ticket_id)  # type: ignore[arg-type]
                order.link_ticket(ticket_id, customer)  # type: ignore[arg-type]
            if order.changes:
                await uow.orders.update(order)
                await uow.audit_logs.add(
                    TicketAuditLogRecord.create(
                        org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="order_updated",
                        actor_user_id=actor_user_id, resource_type="order", resource_id=str(order.id),
                        metadata={
                            "order_number": order.order_number, "changed": list(order.changes),
                            "payment_status": order.payment_status.value,
                            "fulfillment_status": order.fulfillment_status.value,
                        },
                    )
                )
                await uow.commit()
            return _to_dto(order)

    # --- Payments ledger ---------------------------------------------------------------

    async def list_payments(self, *, org_id: OrgId, actor_user_id: UserId, order_id: UUID) -> list[OrderPaymentDTO]:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            order = await self._get(uow, org_id=org_id, order_id=order_id)
            return [_payment_dto(e) for e in await uow.order_payments.list_for_order(order.id)]

    async def record_payment(
        self, *, org_id: OrgId, actor_user_id: UserId, order_id: UUID, kind: str, amount: Decimal | str,
        method: str, reference: str | None = None,
    ) -> tuple[OrderDTO, OrderPaymentDTO]:
        """Record money received for the order (kind "payment") or given back ("refund")."""
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="update")
        async with self._uow_factory() as uow:
            order = await self._get(uow, org_id=org_id, order_id=order_id)
            order.changes.clear()
            entries = await uow.order_payments.list_for_order(order.id)
            entry = await self._record(
                uow, order, entries, kind=kind, amount=amount, method=method, reference=reference,
                actor_user_id=actor_user_id,
            )
            await self._save(uow, order, actor_user_id)
            await uow.commit()
            return _to_dto(order), _payment_dto(entry)

    async def void_payment(
        self, *, org_id: OrgId, actor_user_id: UserId, order_id: UUID, payment_id: UUID,
    ) -> tuple[OrderDTO, OrderPaymentDTO]:
        """Cancel a payment or refund recorded by mistake (it stays on record, marked void).
        Managers only (organization:update): it changes money and commission already recorded."""
        await self._assert_manager(org_id, actor_user_id)
        async with self._uow_factory() as uow:
            order = await self._get(uow, org_id=org_id, order_id=order_id)
            order.changes.clear()
            entries = await uow.order_payments.list_for_order(order.id)
            entry = next((e for e in entries if e.id == payment_id), None)
            if entry is None:
                raise OrderPaymentNotFoundError(payment_id)
            if entry.voided_at is not None:
                raise InvalidOrderError("This entry is already void")
            await self._void(uow, order, entries, entry, actor_user_id)
            await self._save(uow, order, actor_user_id)
            await uow.commit()
            return _to_dto(order), _payment_dto(entry)

    async def _assert_manager(self, org_id: OrgId, user_id: UserId) -> None:
        if not await self._permission_checker.has_permission(user_id=user_id, org_id=org_id, resource="organization",
                                                  action="update"):
            raise InsufficientTicketPermissionError("organization:update")

    async def _get(self, uow, *, org_id: OrgId, order_id: UUID) -> Order:
        order = await uow.orders.get_by_id(order_id)
        if order is None or order.org_id != org_id:
            raise OrderNotFoundError(order_id)
        return order

    async def _record(
        self, uow, order: Order, entries: list[OrderPayment], *, kind: str, amount, method: str,
        reference: str | None, actor_user_id: UserId,
    ) -> OrderPayment:
        entry = OrderPayment.create(
            order=order, kind=kind, amount=amount, method=method, reference=reference,
            recorded_by_user_id=actor_user_id,
        )
        if entry.kind == PaymentKind.PAYMENT and order.commission_user_id is None and order.assignee_user_id:
            # The handler at the first payment earns the commission, with their rule as it is now.
            rule = await uow.commissions.get_rule(order.org_id, order.assignee_user_id)
            if rule is not None:
                order.start_commission(
                    user_id=order.assignee_user_id, kind=rule.kind.value, value=rule.value,
                    currency=rule.currency or order.currency,
                )
        entries.append(entry)
        paid, any_refund, any_payment = ledger_totals(entries)
        if order.commission_user_id is not None:
            due = order.commission_due(paid=paid, any_payment=any_payment)
            entry.commission_user_id = order.commission_user_id
            entry.commission_amount = due - (order.commission_amount or Decimal("0.00"))
            entry.commission_currency = order.commission_currency
            order.commission_amount = due
        order.settle(paid=paid, any_refund=any_refund, any_payment=any_payment)
        await uow.order_payments.add(entry)
        await uow.audit_logs.add(
            TicketAuditLogRecord.create(
                org_id=order.org_id, category=TicketAuditEventCategory.TICKET_CHANGE,
                action="order_payment_recorded" if entry.kind == PaymentKind.PAYMENT else "order_refund_recorded",
                actor_user_id=actor_user_id, resource_type="order", resource_id=str(order.id),
                metadata={
                    "order_number": order.order_number, "amount": f"{entry.amount:.2f}", "currency": entry.currency,
                    "method": entry.method.value, "payment_status": order.payment_status.value,
                },
            )
        )
        return entry

    async def _void(self, uow, order: Order, entries: list[OrderPayment], entry: OrderPayment, actor_user_id) -> None:
        entry.voided_at, entry.voided_by_user_id = utcnow(), actor_user_id
        paid, any_refund, any_payment = ledger_totals(entries)
        if paid < 0:
            entry.voided_at = entry.voided_by_user_id = None
            raise InvalidOrderError("Refunds would be more than the payments left: void the refund first")
        if order.commission_user_id is not None:
            order.commission_amount = sum(
                (e.commission_amount or Decimal("0.00") for e in entries if e.voided_at is None), Decimal("0.00")
            )
            order._changed("commission")
        order.settle(paid=paid, any_refund=any_refund, any_payment=any_payment)
        await uow.order_payments.void(entry)
        await uow.audit_logs.add(
            TicketAuditLogRecord.create(
                org_id=order.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="order_payment_voided",
                actor_user_id=actor_user_id, resource_type="order", resource_id=str(order.id),
                metadata={
                    "order_number": order.order_number, "kind": entry.kind.value, "amount": f"{entry.amount:.2f}",
                    "currency": entry.currency, "payment_status": order.payment_status.value,
                },
            )
        )

    async def _apply_status(self, uow, order: Order, entries: list[OrderPayment], status: str, actor_user_id) -> None:
        """The quick status choice on the order page, kept for convenience: it records the
        matching ledger entry (method "other") instead of only changing a label."""
        if status == PaymentStatus.RECEIVED.value:
            _, _, any_payment = ledger_totals(entries)
            if order.outstanding > 0 or (order.amount == 0 and not any_payment):
                await self._record(uow, order, entries, kind="payment", amount=order.outstanding, method="other",
                                   reference=None, actor_user_id=actor_user_id)
        elif status == PaymentStatus.REFUNDED.value:
            if order.amount_paid <= 0:
                raise InvalidOrderError("Only a received payment can be marked as refunded")
            await self._record(uow, order, entries, kind="refund", amount=order.amount_paid, method="other",
                               reference=None, actor_user_id=actor_user_id)
        elif status == PaymentStatus.PENDING.value:
            if any(e.voided_at is None for e in entries):
                await self._assert_manager(order.org_id, actor_user_id)  # voids recorded payments
            for entry in [e for e in entries if e.voided_at is None and e.kind == PaymentKind.REFUND] + [
                e for e in entries if e.voided_at is None and e.kind == PaymentKind.PAYMENT
            ]:
                await self._void(uow, order, entries, entry, actor_user_id)
        elif status == PaymentStatus.PARTIALLY_PAID.value:
            raise InvalidOrderError("Record a payment with its amount to mark the order partly paid")
        else:
            raise InvalidOrderError("Payment status must be pending, received or refunded")

    async def _save(self, uow, order: Order, actor_user_id) -> None:
        if order.changes:
            await uow.orders.update(order)

