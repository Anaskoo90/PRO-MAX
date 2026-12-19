"""Orders: what a store sold, usually tied to the ticket where the customer asked for it.

An order records the product or service, its price and currency, the payments made for it
(recorded only: GuildDesk never takes or moves money), the fulfilment status, who on the
team handles it, and internal notes. Numbered per organization (#1, #2, ...).

Payments are a ledger: each payment or refund is recorded with its amount, method and an
optional reference (a transfer number, say), and is never edited; a mistaken one is voided.
The order's payment status follows from the ledger:
- pending: nothing paid (or everything voided);
- partially_paid: some, not all, of the price is paid (after refunds);
- received: the price is paid in full;
- refunded: payments were made and all of it was refunded.
A payment can't exceed what is left to pay, nor a refund what was paid.

Commission (see domain/commissions.py) is earned as the money comes in: the handler at the
first payment earns it, with their rule as it was then (a snapshot), in proportion to the
part of the price paid so far. Each ledger entry carries the commission it added (a payment)
or took back (a refund, negative), so a refund is deducted in the month it happens.

Rules:
- amount: 0 to 99,999,999.99, two decimals; currency: three letters (ISO 4217 style);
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
    PARTIALLY_PAID = "partially_paid"
    RECEIVED = "received"
    REFUNDED = "refunded"


class PaymentKind(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"


class PaymentMethod(StrEnum):
    CASH = "cash"
    BANK_TRANSFER = "bank_transfer"
    CARD = "card"
    WALLET = "wallet"  # mobile wallets: Vodafone Cash, InstaPay, ...
    PAYPAL = "paypal"
    CRYPTO = "crypto"
    OTHER = "other"


MAX_REFERENCE = 120
_CENT = Decimal("0.01")


class FulfillmentStatus(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class OrderNotFoundError(EntityNotFoundError):
    def __init__(self, order_id: object) -> None:
        super().__init__("Order", order_id)


class OrderPaymentNotFoundError(EntityNotFoundError):
    def __init__(self, payment_id: object) -> None:
        super().__init__("OrderPayment", payment_id)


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
    amount_paid: Decimal = Decimal("0.00")
    # The earner's rule when the first payment came in (kind "percent" or "fixed", its value).
    commission_rule_kind: str | None = None
    commission_rule_value: Decimal | None = None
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

    @property
    def outstanding(self) -> Decimal:
        return max(self.amount - self.amount_paid, Decimal("0.00"))

    def start_commission(self, *, user_id: UserId, kind: str, value: Decimal, currency: str) -> None:
        """Snapshot the earner and their rule (done once, at the first payment)."""
        self.commission_user_id = user_id
        self.commission_rule_kind, self.commission_rule_value = kind, value
        self.commission_currency = currency
        self.commission_amount = Decimal("0.00")
        self._changed("commission")

    def commission_due(self, *, paid: Decimal, any_payment: bool) -> Decimal:
        """The commission earned once `paid` of the price is in (capped at the full price)."""
        if self.commission_rule_kind is None or self.commission_rule_value is None or not any_payment:
            return Decimal("0.00")
        share = Decimal(1) if self.amount == 0 else min(max(paid, Decimal(0)), self.amount) / self.amount
        if self.commission_rule_kind == "percent":
            full = self.amount * self.commission_rule_value / Decimal(100)
        else:
            full = self.commission_rule_value
        return (full * share).quantize(_CENT, rounding=ROUND_HALF_UP)

    def check_entry(self, *, kind: PaymentKind, amount: Decimal) -> None:
        if kind == PaymentKind.PAYMENT:
            if amount > self.outstanding:
                raise InvalidOrderError(
                    f"That's more than what's left to pay ({self.outstanding:.2f} {self.currency})"
                )
            if amount == 0 and not (self.amount == 0 and self.amount_paid == 0):
                raise InvalidOrderError("A payment must be more than 0")
        else:
            if amount <= 0:
                raise InvalidOrderError("A refund must be more than 0")
            if amount > self.amount_paid:
                raise InvalidOrderError(f"You can refund at most what was paid ({self.amount_paid:.2f} {self.currency})")

    def settle(self, *, paid: Decimal, any_refund: bool, any_payment: bool) -> None:
        """Bring the payment status, paid amount and paid date in line with the ledger."""
        if not any_payment:
            status = PaymentStatus.PENDING
        elif paid <= 0 and any_refund:
            status = PaymentStatus.REFUNDED
        elif paid >= self.amount:
            status = PaymentStatus.RECEIVED  # includes a 0-price order with its 0 payment
        else:
            status = PaymentStatus.PARTIALLY_PAID
        if paid != self.amount_paid:
            self.amount_paid = paid
            self._changed("amount_paid")
        if status != self.payment_status:
            self.payment_status = status
            self._changed("payment_status")
        if status == PaymentStatus.RECEIVED and self.paid_at is None:
            self.paid_at = utcnow()
        elif status not in (PaymentStatus.RECEIVED, PaymentStatus.REFUNDED):
            self.paid_at = None
        if not any_payment and self.commission_user_id is not None:
            # Nothing paid any more (all voided): as if the order had never been paid.
            self.commission_user_id = self.commission_amount = self.commission_currency = None
            self.commission_rule_kind = self.commission_rule_value = None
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


def clean_reference(reference: str | None) -> str | None:
    text = (reference or "").strip()
    if len(text) > MAX_REFERENCE:
        raise InvalidOrderError(f"The reference can have at most {MAX_REFERENCE} characters")
    return text or None


@dataclass
class OrderPayment:
    """One payment or refund recorded for an order. Never edited; voided if it was a mistake."""

    id: EntityId
    org_id: OrgId
    order_id: EntityId
    kind: PaymentKind
    amount: Decimal
    currency: str
    method: PaymentMethod
    reference: str | None
    recorded_by_user_id: UserId
    recorded_at: datetime
    commission_user_id: UserId | None = None
    commission_amount: Decimal | None = None  # added (payment) or taken back (refund, negative)
    commission_currency: str | None = None
    voided_at: datetime | None = None
    voided_by_user_id: UserId | None = None

    @classmethod
    def create(
        cls, *, order: Order, kind: str, amount: Decimal | str, method: str, reference: str | None,
        recorded_by_user_id: UserId,
    ) -> "OrderPayment":
        try:
            entry_kind = PaymentKind(kind)
        except ValueError as exc:
            raise InvalidOrderError("Record a payment or a refund") from exc
        try:
            entry_method = PaymentMethod(method)
        except ValueError as exc:
            raise InvalidOrderError(
                "The method must be cash, bank_transfer, card, wallet, paypal, crypto or other"
            ) from exc
        value = clean_amount(amount)
        order.check_entry(kind=entry_kind, amount=value)
        return cls(
            id=EntityId(new_uuid7()), org_id=order.org_id, order_id=order.id, kind=entry_kind, amount=value,
            currency=order.currency, method=entry_method, reference=clean_reference(reference),
            recorded_by_user_id=recorded_by_user_id, recorded_at=utcnow(),
        )

    @property
    def signed(self) -> Decimal:
        return self.amount if self.kind == PaymentKind.PAYMENT else -self.amount


def ledger_totals(entries: list[OrderPayment]) -> tuple[Decimal, bool, bool]:
    """(net paid, any refund, any payment) over the entries that aren't voided."""
    active = [e for e in entries if e.voided_at is None]
    paid = sum((e.signed for e in active), Decimal("0.00"))
    return (
        paid.quantize(_CENT),
        any(e.kind == PaymentKind.REFUND for e in active),
        any(e.kind == PaymentKind.PAYMENT for e in active),
    )
