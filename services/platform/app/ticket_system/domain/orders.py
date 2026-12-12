"""Orders: what a store sold, usually tied to the ticket where the customer asked for it.

An order records the product or service, its price and currency, the payment status
(recorded only: GuildDesk never takes or moves money), the fulfilment status, who on the
team handles it, and internal notes. Numbered per organization (#1, #2, ...).

Rules:
- amount: 0 to 99,999,999.99, two decimals; currency: three letters (ISO 4217 style);
- payment: pending -> received -> refunded; "refunded" only after "received"; any other
  change is allowed (e.g. a mistaken "received" back to "pending");
- fulfilment: new, in_progress, delivered, cancelled; free to change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum

from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError, EntityNotFoundError
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow

MAX_AMOUNT = Decimal("99999999.99")
MAX_TITLE = 200
MAX_NOTES = 2000
_CURRENCY = re.compile(r"^[A-Z]{3}$")


class PaymentStatus(StrEnum):
    PENDING = "pending"
    RECEIVED = "received"
    REFUNDED = "refunded"


class FulfillmentStatus(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class OrderNotFoundError(EntityNotFoundError):
    def __init__(self, order_id: object) -> None:
        super().__init__("Order", order_id)


class InvalidOrderError(BusinessRuleViolationError):
    def __init__(self, message: str) -> None:
        super().__init__("order_invalid", message)


def clean_title(title: str) -> str:
    text = (title or "").strip()
    if not text:
        raise InvalidOrderError("An order needs a product or service name")
    if len(text) > MAX_TITLE:
        raise InvalidOrderError(f"The product or service name can have at most {MAX_TITLE} characters")
    return text


def clean_amount(amount: Decimal | str | float | int) -> Decimal:
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError) as exc:
        raise InvalidOrderError("The amount must be a number") from exc
    if not value.is_finite() or value < 0 or value > MAX_AMOUNT:
        raise InvalidOrderError(f"The amount must be between 0 and {MAX_AMOUNT}")
    if value != value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
        raise InvalidOrderError("The amount can have at most two decimals")
    return value.quantize(Decimal("0.01"))


def clean_currency(currency: str) -> str:
    code = (currency or "").strip().upper()
    if not _CURRENCY.match(code):
        raise InvalidOrderError("The currency must be a three-letter code, such as USD or EGP")
    return code


def clean_notes(notes: str) -> str:
    text = (notes or "").strip()
    if len(text) > MAX_NOTES:
        raise InvalidOrderError(f"Notes can have at most {MAX_NOTES} characters")
    return text


@dataclass
class Order:
    id: EntityId
    org_id: OrgId
    order_number: int
    title: str
    amount: Decimal
    currency: str
    payment_status: PaymentStatus
    fulfillment_status: FulfillmentStatus
    created_by_user_id: UserId
    created_at: datetime
    updated_at: datetime
    ticket_id: EntityId | None = None
    assignee_user_id: UserId | None = None
    notes: str = ""
    customer_discord_user_id: str | None = None
    paid_at: datetime | None = None
    commission_user_id: UserId | None = None
    commission_amount: Decimal | None = None
    commission_currency: str | None = None
    changes: list[str] = field(default_factory=list, repr=False)

    @classmethod
    def create(
        cls, *, org_id: OrgId, order_number: int, title: str, amount: Decimal | str, currency: str,
        created_by_user_id: UserId, ticket_id: EntityId | None = None, assignee_user_id: UserId | None = None,
        notes: str = "", customer_discord_user_id: str | None = None,
    ) -> "Order":
        now = utcnow()
        return cls(
            id=EntityId(new_uuid7()), org_id=org_id, order_number=order_number, title=clean_title(title),
            amount=clean_amount(amount), currency=clean_currency(currency), payment_status=PaymentStatus.PENDING,
            fulfillment_status=FulfillmentStatus.NEW, created_by_user_id=created_by_user_id, created_at=now,
            updated_at=now, ticket_id=ticket_id, assignee_user_id=assignee_user_id, notes=clean_notes(notes),
            customer_discord_user_id=customer_discord_user_id,
        )

    def _changed(self, name: str) -> None:
        if name not in self.changes:
            self.changes.append(name)
        self.updated_at = utcnow()

    def rename(self, title: str) -> None:
        value = clean_title(title)
        if value != self.title:
            self.title = value
            self._changed("title")

    def set_price(self, *, amount: Decimal | str | None = None, currency: str | None = None) -> None:
        if amount is not None:
            value = clean_amount(amount)
            if value != self.amount:
                self.amount = value
                self._changed("amount")
        if currency is not None:
            code = clean_currency(currency)
            if code != self.currency:
                self.currency = code
                self._changed("currency")

    def set_payment_status(self, status: str) -> None:
        try:
            target = PaymentStatus(status)
        except ValueError as exc:
            raise InvalidOrderError("Payment status must be pending, received or refunded") from exc
        if target == self.payment_status:
            return
        if target == PaymentStatus.REFUNDED and self.payment_status != PaymentStatus.RECEIVED:
            raise InvalidOrderError("Only a received payment can be marked as refunded")
        previous = self.payment_status
        self.payment_status = target
        if target == PaymentStatus.RECEIVED and previous == PaymentStatus.PENDING:
            self.paid_at = utcnow()
        elif target == PaymentStatus.PENDING:
            self.paid_at = None
            self.clear_commission()
        self._changed("payment_status")

    def record_commission(self, *, user_id: UserId, amount: Decimal, currency: str) -> None:
        """Snapshot of the handler's commission when the payment is received."""
        self.commission_user_id, self.commission_amount, self.commission_currency = user_id, amount, currency
        self._changed("commission")

    def clear_commission(self) -> None:
        if self.commission_user_id is not None:
            self.commission_user_id = self.commission_amount = self.commission_currency = None
            self._changed("commission")

    def set_fulfillment_status(self, status: str) -> None:
        try:
            target = FulfillmentStatus(status)
        except ValueError as exc:
            raise InvalidOrderError("Fulfilment status must be new, in_progress, delivered or cancelled") from exc
        if target != self.fulfillment_status:
            self.fulfillment_status = target
            self._changed("fulfillment_status")

    def assign(self, user_id: UserId | None) -> None:
        if user_id != self.assignee_user_id:
            self.assignee_user_id = user_id
            self._changed("assignee_user_id")

    def set_notes(self, notes: str) -> None:
        value = clean_notes(notes)
        if value != self.notes:
            self.notes = value
            self._changed("notes")

    def link_ticket(self, ticket_id: EntityId | None, customer_discord_user_id: str | None) -> None:
        if ticket_id != self.ticket_id:
            self.ticket_id = ticket_id
            self.customer_discord_user_id = customer_discord_user_id
            self._changed("ticket_id")
