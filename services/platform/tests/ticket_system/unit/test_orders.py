"""Orders: domain rules and the service's permissions, numbering and isolation."""

from decimal import Decimal

import pytest

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.ticket_system.application.orders import OrderService
from app.ticket_system.domain.entities import Ticket
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError, TicketNotFoundError
from app.ticket_system.domain.orders import InvalidOrderError, Order, OrderNotFoundError
from app.ticket_system.domain.value_objects import TicketActor
from tests.ticket_system.unit.fakes import AllowOnlyActionsPermissionChecker, FakeTicketUnitOfWork


class FakeOrderRepository:
    def __init__(self) -> None:
        self.orders: dict = {}
        self.numbers: dict = {}

    async def next_order_number(self, org_id) -> int:
        self.numbers[org_id] = self.numbers.get(org_id, 0) + 1
        return self.numbers[org_id]

    async def get_by_id(self, order_id):
        return self.orders.get(order_id)

    async def search(self, *, org_id, ticket_id=None, payment_status=None, fulfillment_status=None,
                     assignee_user_id=None, page=1, page_size=20, customer_discord_user_id=None):
        found = [
            o for o in self.orders.values()
            if o.org_id == org_id and (ticket_id is None or o.ticket_id == ticket_id)
            and (customer_discord_user_id is None or o.customer_discord_user_id == customer_discord_user_id)
            and (not payment_status or o.payment_status == payment_status)
        ]
        return found, len(found)

    async def add(self, order) -> None:
        self.orders[order.id] = order

    async def update(self, order) -> None:
        self.orders[order.id] = order


def _order(**overrides) -> Order:
    values = dict(org_id=OrgId(new_uuid7()), order_number=1, title="Boost", amount="10", currency="usd",
                  created_by_user_id=UserId(new_uuid7()))
    values.update(overrides)
    return Order.create(**values)


def test_new_order_is_clean_pending_and_new() -> None:
    order = _order(title="  Rank boost ", amount="25.5", currency=" egp ")
    assert (order.title, order.amount, order.currency) == ("Rank boost", Decimal("25.50"), "EGP")
    assert (order.payment_status.value, order.fulfillment_status.value) == ("pending", "new")


@pytest.mark.parametrize(
    "overrides",
    [dict(title="  "), dict(title="x" * 201), dict(amount="-1"), dict(amount="1.234"), dict(amount="abc"),
     dict(amount="100000000"), dict(currency="US"), dict(currency="U5D"), dict(notes="x" * 2001)],
)
def test_invalid_orders_are_refused(overrides) -> None:
    with pytest.raises(InvalidOrderError):
        _order(**overrides)


def test_refund_only_after_payment_received() -> None:
    from app.ticket_system.domain.orders import OrderPayment

    order = _order()
    with pytest.raises(InvalidOrderError):
        OrderPayment.create(order=order, kind="refund", amount="1", method="cash", reference=None,
                            recorded_by_user_id=order.created_by_user_id)
    with pytest.raises(InvalidOrderError):
        order.set_fulfillment_status("shipped")


@pytest.fixture
def setup():
    uow = FakeTicketUnitOfWork()
    uow.orders = FakeOrderRepository()
    org = OrgId(new_uuid7())
    actor = UserId(new_uuid7())
    ticket = Ticket.create(org_id=org, discord_guild_id="1", ticket_number=1, discord_channel_id="2", title="Help",
                           opener=TicketActor(discord_user_id="555"))
    uow.tickets.tickets[ticket.id] = ticket
    checker = AllowOnlyActionsPermissionChecker(allowed_actions={"read", "update"})
    return OrderService(uow_factory=lambda: uow, permission_checker=checker), uow, org, actor, ticket


@pytest.mark.asyncio
async def test_orders_are_numbered_per_org_linked_to_the_ticket_and_audited(setup) -> None:
    service, uow, org, actor, ticket = setup
    first = await service.create(org_id=org, actor_user_id=actor, title="A", amount="1", currency="USD",
                                 ticket_id=ticket.id)
    second = await service.create(org_id=org, actor_user_id=actor, title="B", amount="2", currency="USD")
    assert (first.order_number, second.order_number) == (1, 2)
    assert first.customer_discord_user_id == "555"  # the ticket's opener is the customer
    assert [r.action for r in uow.audit_logs.records] == ["order_created", "order_created"]


@pytest.mark.asyncio
async def test_a_refused_order_does_not_use_a_number(setup) -> None:
    service, uow, org, actor, _ = setup
    with pytest.raises(InvalidOrderError):
        await service.create(org_id=org, actor_user_id=actor, title="  ", amount="1", currency="USD")
    order = await service.create(org_id=org, actor_user_id=actor, title="A", amount="1", currency="USD")
    assert order.order_number == 1


@pytest.mark.asyncio
async def test_other_organizations_tickets_and_orders_are_not_found(setup) -> None:
    service, uow, org, actor, ticket = setup
    other = OrgId(new_uuid7())
    with pytest.raises(TicketNotFoundError):
        await service.create(org_id=other, actor_user_id=actor, title="A", amount="1", currency="USD",
                             ticket_id=ticket.id)
    order = await service.create(org_id=org, actor_user_id=actor, title="A", amount="1", currency="USD")
    with pytest.raises(OrderNotFoundError):
        await service.get(org_id=other, actor_user_id=actor, order_id=order.id)
    with pytest.raises(OrderNotFoundError):
        await service.update(org_id=other, actor_user_id=actor, order_id=order.id, payment_status="received")


@pytest.mark.asyncio
async def test_permissions_read_to_see_update_to_change(setup) -> None:
    _, uow, org, actor, _ = setup
    reader = OrderService(uow_factory=lambda: uow,
                          permission_checker=AllowOnlyActionsPermissionChecker(allowed_actions={"read"}))
    with pytest.raises(InsufficientTicketPermissionError):
        await reader.create(org_id=org, actor_user_id=actor, title="A", amount="1", currency="USD")
    assert await reader.search(org_id=org, actor_user_id=actor) == ([], 0)


@pytest.mark.asyncio
async def test_update_changes_only_what_is_sent(setup) -> None:
    service, uow, org, actor, _ = setup
    order = await service.create(org_id=org, actor_user_id=actor, title="A", amount="1", currency="USD",
                                 assignee_user_id=actor)
    updated = await service.update(org_id=org, actor_user_id=actor, order_id=order.id, notes="paid by card")
    assert updated.assignee_user_id == actor and updated.notes == "paid by card"
    cleared = await service.update(org_id=org, actor_user_id=actor, order_id=order.id, assignee_user_id=None)
    assert cleared.assignee_user_id is None
    before = len(uow.audit_logs.records)
    await service.update(org_id=org, actor_user_id=actor, order_id=order.id, notes="paid by card")  # no change
    assert len(uow.audit_logs.records) == before
