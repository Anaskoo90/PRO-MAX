# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Handing tickets over at shift end and sharing out unclaimed ones, over real HTTP.

Members: Lead and Mona are on shift now; Sara has shifts but none now (hers ended); Bob is not
in the schedule. All four linked their Discord accounts through the real flow.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def test_tickets_are_handed_over_at_shift_end_and_shared_out_evenly(http_env) -> None:
    tenant = await http_env.create_tenant("assign")
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    org = f"{API}/organizations/{tenant.org_id}"

    async def ok(response, status=(200, 201, 204)):
        assert response.status_code in status, response.text
        return response.json()["data"] if response.content else None

    people = {}
    for i, name in enumerate(("Lead", "Mona", "Sara", "Bob")):
        user = await _add_member(http_env, tenant, name)
        login = await http_env.client.post(f"{API}/auth/login", json={
            "org_slug": tenant.slug, "email": str(user.email), "password": PASSWORD})
        headers = http_env.bearer(login.json())
        code = (await ok(await http_env.client.post(f"{org}/discord/member-link-code", headers=headers)))["code"]
        discord_id = f"8000000000000000{i:02d}"
        await ok(await http_env.client.post(f"{API}/discord/member-links", headers=_bot(), json={
            "code": code, "discord_guild_id": guild, "discord_user_id": discord_id}))
        people[name] = (user, discord_id, headers)

    today = datetime.now(UTC).weekday()
    for name, weekday in (("Lead", today), ("Mona", today), ("Sara", (today + 1) % 7)):
        await ok(await http_env.client.post(f"{org}/shifts", headers=owner, json={
            "user_id": str(people[name][0].id), "weekday": weekday, "start_time": "00:00", "end_time": "23:59",
            "timezone": "UTC"}))

    async def claimed_by(name):
        ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
        await ok(await http_env.client.post(f"{API}/discord/tickets/{ticket.id}/claim", headers=_bot(),
                                            json={"claimant_discord_user_id": people[name][1]}))
        return ticket

    t_sara = await claimed_by("Sara")  # her shift isn't now: handed over
    t_bob = await claimed_by("Bob")  # not in the schedule: left alone
    t_open1 = await make_ticket(DB, tenant.org_id, guild_id=guild)
    t_open2 = await make_ticket(DB, tenant.org_id, guild_id=guild)
    t_lead = await claimed_by("Lead")  # on shift: stays

    # Off by default; plain members can see the setting but not change it or run it.
    assert (await ok(await http_env.client.get(f"{org}/staff/auto-assign", headers=people["Bob"][2]))) == {
        "enabled": False}
    assert (await http_env.client.put(f"{org}/staff/auto-assign", headers=people["Bob"][2],
                                      json={"enabled": True})).status_code == 403
    assert (await http_env.client.post(f"{org}/staff/auto-assign/run", headers=people["Bob"][2])).status_code == 403
    assert (await ok(await http_env.client.put(f"{org}/staff/auto-assign", headers=owner, json={"enabled": True}))) \
        == {"enabled": True}

    moves = await ok(await http_env.client.post(f"{org}/staff/auto-assign/run", headers=owner))
    by_ticket = {m["ticket_id"]: m for m in moves}
    lead, mona = str(people["Lead"][0].id), str(people["Mona"][0].id)
    assert set(by_ticket) == {str(t_sara.id), str(t_open1.id), str(t_open2.id)}
    assert by_ticket[str(t_sara.id)] == {"ticket_id": str(t_sara.id), "ticket_number": t_sara.ticket_number,
                                         "kind": "handed_over", "from_user_id": str(people["Sara"][0].id),
                                         "to_user_id": mona}  # Mona held none, Lead one
    assert by_ticket[str(t_open1.id)]["kind"] == by_ticket[str(t_open2.id)]["kind"] == "assigned"
    assert {by_ticket[str(t_open1.id)]["to_user_id"], by_ticket[str(t_open2.id)]["to_user_id"]} == {lead, mona}

    async def ticket(t):
        return await ok(await http_env.client.get(f"{org}/tickets/{t.id}", headers=owner))

    assert (await ticket(t_sara))["claimed_by_discord_user_id"] == people["Mona"][1]
    assert (await ticket(t_bob))["claimed_by_discord_user_id"] == people["Bob"][1]
    assert (await ticket(t_lead))["claimed_by_discord_user_id"] == people["Lead"][1]
    opened = await ticket(t_open1)
    assert opened["status"] == "claimed" and opened["claimed_by_user_id"] in (lead, mona)

    # Told in Discord (through the bot) and in Mona's notifications.
    notes = await ok(await http_env.client.get(f"{org}/tickets/{t_sara.id}/messages", headers=owner))
    assert [(n["delivery_status"], "Sara's shift has ended" in n["body"]) for n in notes] == [("pending", True)]
    inbox = await ok(await http_env.client.get(f"{API}/users/me/notifications", headers=people["Mona"][2]))
    assert f"Ticket #{t_sara.ticket_number} is yours now" in [n["subject"] for n in inbox]
    timeline = await ok(await http_env.client.get(f"{org}/tickets/{t_sara.id}/timeline", headers=owner))
    assert timeline[-1]["action"] == "ticket_handed_over"

    # Nothing left to do: a second pass moves nothing.
    assert await ok(await http_env.client.post(f"{org}/staff/auto-assign/run", headers=owner)) == []

    # Turned off: a pass does nothing to this organization.
    await ok(await http_env.client.put(f"{org}/staff/auto-assign", headers=owner, json={"enabled": False}))
    late = await make_ticket(DB, tenant.org_id, guild_id=guild)
    from app.main import ticket_system_module

    await ticket_system_module.distribution_service.run_all()
    assert (await ticket(late))["status"] == "open"
