"""Orders service: create, search, read and update a store's orders.

Permissions reuse the ticket permissions every member has: ticket:read to see orders,
ticket:update to create or change them. The assignee must be someone who can read tickets
in the same organization. An order or ticket of another organization is "not found".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.exceptions import TicketNotFoundError
from app.ticket_system.domain.orders import InvalidOrderError, Order, OrderNotFoundError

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


def _to_dto(order: Order) -> OrderDTO:
    return OrderDTO(
        id=order.id, order_number=order.order_number, ticket_id=order.ticket_id,
        customer_discord_user_id=order.customer_discord_user_id, title=order.title, amount=order.amount,
        currency=order.currency, payment_status=order.payment_status.value,
        fulfillment_status=order.fulfillment_status.value, assignee_user_id=order.assignee_user_id,
        notes=order.notes, created_by_user_id=order.created_by_user_id, created_at=order.created_at,
        updated_at=order.updated_at, paid_at=order.paid_at, commission_user_id=order.commission_user_id,
        commission_amount=order.commission_amount, commission_currency=order.commission_currency,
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
    ) -> tuple[list[OrderDTO], int]:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            orders, total = await uow.orders.search(
                org_id=org_id, ticket_id=ticket_id, payment_status=payment_status,
                fulfillment_status=fulfillment_status, assignee_user_id=assignee_user_id,
                page=page, page_size=page_size,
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
            order.set_price(amount=amount, currency=currency)
            if payment_status is not None:
                order.set_payment_status(payment_status)
            if fulfillment_status is not None:
                order.set_fulfillment_status(fulfillment_status)
            if notes is not None:
                order.set_notes(notes)
            if assignee_user_id is not _UNSET:
                order.assign(assignee_user_id)  # type: ignore[arg-type]
            if ticket_id is not _UNSET:
                customer = await self._ticket_customer(uow, org_id=org_id, ticket_id=ticket_id)  # type: ignore[arg-type]
                order.link_ticket(ticket_id, customer)  # type: ignore[arg-type]
            if (
                "payment_status" in order.changes and order.payment_status.value == "received"
                and order.commission_user_id is None and order.assignee_user_id is not None
            ):
                # Snapshot the handler's commission with their rule as it is now.
                rule = await uow.commissions.get_rule(org_id, order.assignee_user_id)
                if rule is not None:
                    amount, currency = rule.commission_for(amount=order.amount, currency=order.currency)
                    order.record_commission(user_id=order.assignee_user_id, amount=amount, currency=currency)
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
