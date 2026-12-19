"""Staff commissions: recorded and calculated only. GuildDesk never pays anyone.

Each staff member can have one rule: a percentage of each order's price, or a fixed
amount per order (in the rule's currency). The person handling an order when its first
payment is recorded earns its commission, with their rule *at that moment* (a snapshot: a
later rule change does not rewrite history). It is earned as the money comes in: after
paying 40% of the price, 40% of the commission. Each payment records what it added and
each refund what it took back, so a month's statement counts the payments and refunds of
that month. A voided entry no longer counts. A month's statement per person can be approved
by a manager; the approval stores the totals it approved, so later changes are visible.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum

from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError, EntityNotFoundError
from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow

_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
MAX_FIXED = Decimal("99999999.99")


class CommissionKind(StrEnum):
    PERCENT = "percent"
    FIXED = "fixed"


class InvalidCommissionError(BusinessRuleViolationError):
    def __init__(self, message: str) -> None:
        super().__init__("commission_invalid", message)


def parse_month(month: str) -> tuple[datetime, datetime]:
    """'2026-12' -> [2026-12-01, 2027-01-01) in UTC."""
    from datetime import UTC

    match = _MONTH.match(month or "")
    if not match:
        raise InvalidCommissionError("The month must look like 2026-12")
    year, mon = int(match.group(1)), int(match.group(2))
    start = datetime(year, mon, 1, tzinfo=UTC)
    end = datetime(year + (mon == 12), 1 if mon == 12 else mon + 1, 1, tzinfo=UTC)
    return start, end


@dataclass
class CommissionRule:
    org_id: OrgId
    user_id: UserId
    kind: CommissionKind
    value: Decimal
    currency: str | None
    updated_by_user_id: UserId
    updated_at: datetime

    @classmethod
    def create(
        cls, *, org_id: OrgId, user_id: UserId, kind: str, value: Decimal | str, currency: str | None,
        updated_by_user_id: UserId,
    ) -> "CommissionRule":
        try:
            rule_kind = CommissionKind(kind)
        except ValueError as exc:
            raise InvalidCommissionError("The commission must be a percent or a fixed amount") from exc
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise InvalidCommissionError("The commission value must be a number") from exc
        if not amount.is_finite() or amount < 0:
            raise InvalidCommissionError("The commission value cannot be negative")
        if amount != amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
            raise InvalidCommissionError("The commission value can have at most two decimals")
        code: str | None = None
        if rule_kind == CommissionKind.PERCENT:
            if amount > 100:
                raise InvalidCommissionError("A percentage commission must be between 0 and 100")
        else:
            if amount > MAX_FIXED:
                raise InvalidCommissionError(f"A fixed commission can be at most {MAX_FIXED}")
            code = (currency or "").strip().upper()
            if not _CURRENCY.match(code):
                raise InvalidCommissionError("A fixed commission needs a three-letter currency, such as USD")
        return cls(
            org_id=org_id, user_id=user_id, kind=rule_kind, value=amount.quantize(Decimal("0.01")),
            currency=code, updated_by_user_id=updated_by_user_id, updated_at=utcnow(),
        )

    def commission_for(self, *, amount: Decimal, currency: str) -> tuple[Decimal, str]:
        """The commission for one order of `amount` `currency`."""
        if self.kind == CommissionKind.PERCENT:
            value = (amount * self.value / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            return value, currency
        return self.value, self.currency or currency


class CommissionRuleNotFoundError(EntityNotFoundError):
    def __init__(self, user_id: object) -> None:
        super().__init__("CommissionRule", user_id)


class CommissionMemberNotFoundError(EntityNotFoundError):
    """Commissions are only set for active members of the organization."""

    def __init__(self, user_id: object) -> None:
        super().__init__("Member", user_id)
