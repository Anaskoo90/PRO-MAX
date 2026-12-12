"""Commissions: rule validation, calculation, snapshot at payment, statements, approval."""

from decimal import Decimal

import pytest

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.ticket_system.application.commissions import CommissionService
from app.ticket_system.application.orders import OrderService
from app.ticket_system.domain.commissions import CommissionRule, InvalidCommissionError, parse_month
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError
from tests.ticket_system.unit.fakes import AllowOnlyActionsPermissionChecker, FakeTicketUnitOfWork
from tests.ticket_system.unit.test_orders import FakeOrderRepository


class FakeCommissionRepository:
    def __init__(self) -> None:
        self.rules, self.approvals = {}, {}

    async def get_rule(self, org_id, user_id):
        return self.rules.get((org_id, user_id))

    async def list_rules(self, org_id):
        return [r for (o, _), r in self.rules.items() if o == org_id]

    async def save_rule(self, rule) -> None:
        self.rules[(rule.org_id, rule.user_id)] = rule

    async def delete_rule(self, org_id, user_id) -> None:
        self.rules.pop((org_id, user_id), None)

    async def list_approvals(self, org_id, month):
        class Row:
            def __init__(self, d):
                self.__dict__.update(d)
        return {u: Row(v) for (o, u, m), v in self.approvals.items() if o == org_id and m == month}

    async def approve(self, *, org_id, user_id, month, totals, approved_by, approved_at) -> None:
        self.approvals[(org_id, user_id, month)] = dict(totals=totals, approved_by_user_id=approved_by,
                                                         approved_at=approved_at)


class PaidOrders(FakeOrderRepository):
    async def paid_in(self, *, org_id, start, end, user_id=None):
        return sorted(
            (o for o in self.orders.values() if o.org_id == org_id and o.paid_at and start <= o.paid_at < end
             and o.commission_user_id and (user_id is None or o.commission_user_id == user_id)),
            key=lambda o: o.order_number,
        )


class Checker:
    """Members read tickets; only `managers` have organization:update."""

    def __init__(self, managers) -> None:
        self.managers = set(managers)

    async def has_permission(self, *, user_id, org_id, resource, action) -> bool:
        if resource == "organization":
            return user_id in self.managers
        return action in ("read", "update")


def _rule(kind, value, currency=None):
    return CommissionRule.create(org_id=OrgId(new_uuid7()), user_id=UserId(new_uuid7()), kind=kind, value=value,
                                 currency=currency, updated_by_user_id=UserId(new_uuid7()))


@pytest.mark.parametrize(("kind", "value", "currency"), [
    ("percent", "-1", None), ("percent", "100.01", None), ("percent", "1.234", None), ("fixed", "5", None),
    ("fixed", "5", "US"), ("bonus", "5", "USD"), ("percent", "abc", None),
])
def test_invalid_rules_are_refused(kind, value, currency) -> None:
    with pytest.raises(InvalidCommissionError):
        _rule(kind, value, currency)


def test_percent_uses_the_order_currency_and_rounds_half_up_fixed_uses_its_own() -> None:
    assert _rule("percent", "10").commission_for(amount=Decimal("99.99"), currency="EGP") == (Decimal("10.00"), "EGP")
    assert _rule("percent", "12.5").commission_for(amount=Decimal("0.04"), currency="USD") == (Decimal("0.01"), "USD")
    assert _rule("fixed", "5", "usd").commission_for(amount=Decimal("300"), currency="EGP") == (Decimal("5.00"), "USD")


def test_month_parsing() -> None:
    start, end = parse_month("2026-12")
    assert (start.year, start.month, end.year, end.month) == (2026, 12, 2027, 1)
    with pytest.raises(InvalidCommissionError):
        parse_month("2026-13")


@pytest.fixture
def setup():
    uow = FakeTicketUnitOfWork()
    uow.orders, uow.commissions = PaidOrders(), FakeCommissionRepository()
    org, owner, mate = OrgId(new_uuid7()), UserId(new_uuid7()), UserId(new_uuid7())
    checker = Checker({owner})
    return dict(uow=uow, org=org, owner=owner, mate=mate,
                orders=OrderService(uow_factory=lambda: uow, permission_checker=checker),
                commissions=CommissionService(uow_factory=lambda: uow, permission_checker=checker))


async def _paid_order(s, amount, *, refund=False):
    order = await s["orders"].create(org_id=s["org"], actor_user_id=s["owner"], title="x", amount=amount,
                                     currency="EGP", assignee_user_id=s["mate"])
    await s["orders"].update(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id, payment_status="received")
    if refund:
        await s["orders"].update(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id, payment_status="refunded")
    return order


@pytest.mark.asyncio
async def test_commission_is_a_snapshot_taken_when_the_payment_is_received(setup) -> None:
    s = setup
    await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], kind="percent",
                                    value="10", currency=None)
    await _paid_order(s, "200")
    await _paid_order(s, "50", refund=True)
    await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], kind="percent",
                                    value="50", currency=None)  # later change: history unchanged
    await _paid_order(s, "10")
    from app.platform_core.shared_kernel.utils import utcnow
    [statement] = await s["commissions"].statements(org_id=s["org"], actor_user_id=s["owner"],
                                                    month=utcnow().strftime("%Y-%m"))
    assert statement.totals == {"EGP": Decimal("25.00")}  # 20 + 5; the refunded 5 is out
    assert statement.refunded == {"EGP": Decimal("5.00")}
    assert statement.sales == {"EGP": Decimal("210.00")}


@pytest.mark.asyncio
async def test_back_to_pending_clears_the_commission(setup) -> None:
    s = setup
    await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], kind="fixed",
                                    value="3", currency="USD")
    order = await _paid_order(s, "100")
    back = await s["orders"].update(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id, payment_status="pending")
    assert back.commission_amount is None and back.paid_at is None


@pytest.mark.asyncio
async def test_staff_see_only_their_own_statement_and_cannot_manage(setup) -> None:
    s = setup
    await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], kind="percent",
                                    value="10", currency=None)
    await _paid_order(s, "100")
    from app.platform_core.shared_kernel.utils import utcnow
    month = utcnow().strftime("%Y-%m")
    stranger = UserId(new_uuid7())
    assert await s["commissions"].statements(org_id=s["org"], actor_user_id=stranger, month=month) == []
    assert len(await s["commissions"].statements(org_id=s["org"], actor_user_id=s["mate"], month=month)) == 1
    with pytest.raises(InsufficientTicketPermissionError):
        await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["mate"], user_id=s["mate"], kind="percent",
                                        value="90", currency=None)
    with pytest.raises(InsufficientTicketPermissionError):
        await s["commissions"].approve(org_id=s["org"], actor_user_id=s["mate"], user_id=s["mate"], month=month)


@pytest.mark.asyncio
async def test_approval_records_totals_and_flags_later_changes(setup) -> None:
    s = setup
    await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], kind="percent",
                                    value="10", currency=None)
    order = await _paid_order(s, "100")
    from app.platform_core.shared_kernel.utils import utcnow
    month = utcnow().strftime("%Y-%m")
    approved = await s["commissions"].approve(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], month=month)
    assert approved.approved_totals == {"EGP": "10.00"} and not approved.changed_since_approval
    await s["orders"].update(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id, payment_status="refunded")
    [after] = await s["commissions"].statements(org_id=s["org"], actor_user_id=s["owner"], month=month)
    assert after.changed_since_approval
