"""The payments ledger with known numbers: partial payments, refunds, voids, commission earned
from what is actually paid, statements by the month of each payment or refund."""

from datetime import timedelta
from decimal import Decimal

import pytest

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow
from app.ticket_system.application.commissions import CommissionService
from app.ticket_system.application.orders import OrderService
from app.ticket_system.domain.orders import InvalidOrderError
from tests.ticket_system.unit.fakes import FakeTicketUnitOfWork
from tests.ticket_system.unit.test_commissions import Checker, FakeCommissionRepository, PaidOrders

D = Decimal


@pytest.fixture
def s():
    uow = FakeTicketUnitOfWork()
    uow.orders, uow.commissions = PaidOrders(), FakeCommissionRepository()
    org, owner, mate = OrgId(new_uuid7()), UserId(new_uuid7()), UserId(new_uuid7())
    checker = Checker({owner})
    return dict(uow=uow, org=org, owner=owner, mate=mate,
                orders=OrderService(uow_factory=lambda: uow, permission_checker=checker),
                commissions=CommissionService(uow_factory=lambda: uow, permission_checker=checker))


async def _rule(s, kind, value, currency=None):
    await s["commissions"].set_rule(org_id=s["org"], actor_user_id=s["owner"], user_id=s["mate"], kind=kind,
                                    value=value, currency=currency)


async def _order(s, amount, currency="EGP", assignee=True):
    return await s["orders"].create(org_id=s["org"], actor_user_id=s["owner"], title="Logo", amount=amount,
                                    currency=currency, assignee_user_id=s["mate"] if assignee else None)


async def _pay(s, order, amount, *, kind="payment", method="cash", reference=None):
    return await s["orders"].record_payment(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id, kind=kind,
                                            amount=amount, method=method, reference=reference)


async def _void(s, order, entry):
    return await s["orders"].void_payment(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id,
                                          payment_id=entry.id)


def _month(offset_days=0):
    return (utcnow() + timedelta(days=offset_days)).strftime("%Y-%m")


async def test_partial_payments_refunds_and_voids_with_a_percent_commission(s) -> None:
    await _rule(s, "percent", "10")  # 10% of 1000 = 100 in full
    order = await _order(s, "1000")

    o, first = await _pay(s, order, "400", reference="TX-1")
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("partially_paid", D("400.00"), D("40.00"))
    assert (first.method, first.reference, first.commission_amount) == ("cash", "TX-1", D("40.00"))
    assert o.paid_at is None

    with pytest.raises(InvalidOrderError, match="left to pay"):
        await _pay(s, order, "700")
    o, second = await _pay(s, order, "600", method="wallet")
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("received", D("1000.00"), D("100.00"))
    assert second.commission_amount == D("60.00") and o.paid_at is not None

    o, refund = await _pay(s, order, "250", kind="refund", method="wallet")
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("partially_paid", D("750.00"), D("75.00"))
    assert refund.commission_amount == D("-25.00")
    with pytest.raises(InvalidOrderError, match="at most what was paid"):
        await _pay(s, order, "800", kind="refund")

    o, _ = await _void(s, order, refund)  # the refund was a mistake
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("received", D("1000.00"), D("100.00"))
    o, _ = await _void(s, order, first)
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("partially_paid", D("600.00"), D("60.00"))
    with pytest.raises(InvalidOrderError, match="already void"):
        await _void(s, order, first)

    [statement] = await s["commissions"].statements(org_id=s["org"], actor_user_id=s["owner"], month=_month())
    assert statement.totals == {"EGP": D("60.00")}  # voided entries no longer count
    assert statement.sales == {"EGP": D("600.00")}
    ledger = await s["orders"].list_payments(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id)
    assert [(e.kind, e.amount, e.voided_at is not None) for e in ledger] == [
        ("payment", D("400.00"), True), ("payment", D("600.00"), False), ("refund", D("250.00"), True)]


async def test_a_fixed_commission_and_rounding_add_up_exactly(s) -> None:
    await _rule(s, "fixed", "30", "USD")
    order = await _order(s, "90")
    amounts = []
    for _ in range(3):
        _, entry = await _pay(s, order, "30")
        amounts.append(entry.commission_amount)
    assert amounts == [D("10.00")] * 3 and all(e is not None for e in amounts)

    await _rule(s, "percent", "33.33")
    order = await _order(s, "100")
    entries = [(await _pay(s, order, a))[1].commission_amount for a in ("33.33", "33.33", "33.34")]
    assert entries == [D("11.11"), D("11.11"), D("11.11")] and sum(entries) == D("33.33")


async def test_a_refund_is_deducted_in_its_own_month(s) -> None:
    await _rule(s, "percent", "10")
    order = await _order(s, "200")
    await _pay(s, order, "200")
    await _pay(s, order, "200", kind="refund")
    s["uow"].order_payments.entries[-1].recorded_at = utcnow() + timedelta(days=40)  # refunded the month after

    [this_month] = await s["commissions"].statements(org_id=s["org"], actor_user_id=s["owner"], month=_month())
    assert this_month.totals == {"EGP": D("20.00")} and this_month.refunded == {}
    [next_month] = await s["commissions"].statements(org_id=s["org"], actor_user_id=s["owner"], month=_month(40))
    assert next_month.totals == {"EGP": D("-20.00")} and next_month.refunded == {"EGP": D("20.00")}
    assert next_month.sales == {"EGP": D("-200.00")}
    assert next_month.lines[0].refunded and next_month.lines[0].commission_amount == D("-20.00")


async def test_the_earner_and_rule_are_fixed_at_the_first_payment(s) -> None:
    await _rule(s, "percent", "10")
    order = await _order(s, "100")
    await _pay(s, order, "50")
    await _rule(s, "percent", "50")  # a later change doesn't rewrite this order
    o, entry = await _pay(s, order, "50")
    assert entry.commission_amount == D("5.00") and o.commission_amount == D("10.00")

    nobody = await _order(s, "100", assignee=False)
    o, entry = await _pay(s, nobody, "100")
    assert o.commission_amount is None and entry.commission_amount is None and o.payment_status == "received"


async def test_the_quick_status_choice_records_matching_entries(s) -> None:
    await _rule(s, "percent", "10")
    order = await _order(s, "1000")
    await _pay(s, order, "400")
    upd = lambda **kw: s["orders"].update(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id, **kw)  # noqa: E731

    o = await upd(payment_status="received")  # records the remaining 600 (method "other")
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("received", D("1000.00"), D("100.00"))
    o = await upd(payment_status="refunded")  # refunds everything paid
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("refunded", D("0.00"), D("0.00"))
    with pytest.raises(InvalidOrderError):
        await upd(payment_status="refunded")
    with pytest.raises(InvalidOrderError):
        await upd(payment_status="partially_paid")
    o = await upd(payment_status="pending")  # a mistake: every entry voided, as if never paid
    assert (o.payment_status, o.amount_paid, o.commission_amount) == ("pending", D("0.00"), None)
    ledger = await s["orders"].list_payments(org_id=s["org"], actor_user_id=s["owner"], order_id=order.id)
    assert [e.method for e in ledger] == ["cash", "other", "other"] and all(e.voided_at for e in ledger)

    await _pay(s, order, "100")
    with pytest.raises(InvalidOrderError, match="currency"):
        await upd(currency="USD")
    o = await upd(amount="100")  # the price lowered to what was paid: fully paid now
    assert o.payment_status == "received"


async def test_bad_entries_are_refused(s) -> None:
    order = await _order(s, "50")
    for kwargs in ({"amount": "0"}, {"amount": "10", "method": "cheque"}, {"amount": "10", "kind": "gift"},
                   {"amount": "10.001"}, {"amount": "10", "reference": "x" * 121}):
        with pytest.raises(InvalidOrderError):
            await _pay(s, order, **kwargs)
    free = await _order(s, "0")
    o, _ = await _pay(s, free, "0")
    assert o.payment_status == "received"
