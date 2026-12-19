# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Customers over real HTTP and a real database: who opened tickets or has orders, with their
counts and net paid per currency; search by name or Discord id; the ticket and order lists
filtered by customer; another organization's customers never appear."""

from __future__ import annotations

import uuid

import pytest
from app.platform_core.configuration.settings import get_settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.api_sweep.test_endpoint_sweep_http import _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _id() -> str:
    return str(10**17 + uuid.uuid4().int % 10**17)


async def _name(org_id, discord_user_id: str, name: str) -> None:
    engine = create_async_engine(DB)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO ticket_system.discord_member_names (org_id, discord_user_id, display_name, updated_at) "
                "VALUES (:o, :d, :n, now())"), {"o": org_id, "d": discord_user_id, "n": name})
    finally:
        await engine.dispose()


async def test_customers_list_their_tickets_orders_and_what_they_paid(http_env) -> None:
    tenant = await http_env.create_tenant("customers")
    await _seed_and_owner(http_env, tenant)
    headers = http_env.bearer(await http_env.login_ok(tenant))
    org = tenant.org_id
    guild = await link_guild(DB, org, tenant.user.id)
    amira, bob = _id(), _id()
    await _name(org, amira, "Amira_100%")
    first = await make_ticket(DB, org, guild_id=guild, opener_discord_user_id=amira)
    await make_ticket(DB, org, guild_id=guild, opener_discord_user_id=amira)
    await make_ticket(DB, org, guild_id=guild, opener_discord_user_id=bob)

    orders = f"{API}/organizations/{org}/orders"
    order = await http_env.client.post(orders, json={"title": "Gold", "amount": "100", "currency": "EGP",
                                                     "ticket_id": str(first.id)}, headers=headers)
    assert order.status_code == 201, order.text
    oid = order.json()["data"]["id"]
    assert order.json()["data"]["customer_discord_user_id"] == amira
    for body in ({"amount": "60", "method": "cash"}, {"amount": "40", "method": "wallet"},
                 {"kind": "refund", "amount": "15", "method": "cash"}):
        assert (await http_env.client.post(f"{orders}/{oid}/payments", json=body, headers=headers)).status_code == 201
    voided = await http_env.client.post(f"{orders}/{oid}/payments", json={"amount": "5", "method": "cash"},
                                        headers=headers)
    assert voided.status_code in (201, 422)  # fully paid already, or recorded and then voided below
    if voided.status_code == 201:
        pid = voided.json()["data"]["payment"]["id"]
        assert (await http_env.client.post(f"{orders}/{oid}/payments/{pid}/void", headers=headers)).status_code == 200

    # Another organization's customer with the same Discord id is not ours.
    other = await http_env.create_tenant("customers-other")
    await _seed_and_owner(http_env, other)
    await make_ticket(DB, other.org_id, guild_id=await link_guild(DB, other.org_id, other.user.id),
                      opener_discord_user_id=amira)

    url = f"{API}/organizations/{org}/customers"
    listed = await http_env.client.get(url, headers=headers)
    assert listed.status_code == 200, listed.text
    by_id = {c["discord_user_id"]: c for c in listed.json()["data"]}
    assert set(by_id) == {amira, bob} and listed.json()["total"] == 2
    assert by_id[amira] | {"first_seen_at": None, "last_seen_at": None} == {
        "discord_user_id": amira, "display_name": "Amira_100%", "tickets": 2, "open_tickets": 2, "orders": 1,
        "paid": {"EGP": "85.00"}, "first_seen_at": None, "last_seen_at": None}
    assert by_id[bob]["tickets"] == 1 and by_id[bob]["orders"] == 0 and by_id[bob]["paid"] == {}

    # Search by part of the name (LIKE characters are literal) or by the exact Discord id.
    for q, expected in (("amira_100", [amira]), ("100%", [amira]), ("_", [amira]), (bob, [bob]), ("nobody", [])):
        found = await http_env.client.get(url, params={"q": q}, headers=headers)
        assert [c["discord_user_id"] for c in found.json()["data"]] == expected, q

    one = await http_env.client.get(f"{url}/{amira}", headers=headers)
    assert one.status_code == 200 and one.json()["data"]["paid"] == {"EGP": "85.00"}
    assert (await http_env.client.get(f"{url}/{_id()}", headers=headers)).status_code == 404
    assert (await http_env.client.get(f"{url}/not-a-number", headers=headers)).status_code == 422

    tickets = await http_env.client.get(f"{API}/organizations/{org}/tickets",
                                        params={"opener_discord_user_id": amira}, headers=headers)
    assert tickets.status_code == 200 and tickets.json()["total"] == 2
    theirs = await http_env.client.get(orders, params={"customer_discord_user_id": amira}, headers=headers)
    assert [o["id"] for o in theirs.json()["data"]] == [oid]
    none = await http_env.client.get(orders, params={"customer_discord_user_id": bob}, headers=headers)
    assert none.json()["data"] == []
