# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""A ticket's activity history over real HTTP: its own changes and its orders', oldest first,
with only the listed details; messages left out; other tickets' and organizations' kept out."""

from __future__ import annotations

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def test_the_timeline_tells_what_happened_to_a_ticket_and_its_orders(http_env) -> None:
    tenant = await http_env.create_tenant("timeline")
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    other = await make_ticket(DB, tenant.org_id, guild_id=guild)
    lead = await _add_member(http_env, tenant, "Lead")
    base = f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}"

    async def ok(response):
        assert response.status_code in (200, 201), response.text
        return response.json()["data"]

    await ok(await http_env.client.post(f"{API}/discord/tickets/{ticket.id}/claim", headers=_bot(),
                                        json={"claimant_discord_user_id": "700000000000000007"}))
    await ok(await http_env.client.put(f"{base}/priority", headers=owner, json={"priority": "high"}))
    await ok(await http_env.client.post(f"{base}/escalation", headers=owner,
                                        json={"to_user_id": str(lead.id), "reason": "secret reason text"}))
    await ok(await http_env.client.post(f"{base}/messages", headers=owner, json={"body": "hello"}))
    order = await ok(await http_env.client.post(f"{API}/organizations/{tenant.org_id}/orders", headers=owner, json={
        "title": "Logo", "amount": "200", "currency": "EGP", "ticket_id": str(ticket.id)}))
    await ok(await http_env.client.patch(f"{API}/organizations/{tenant.org_id}/orders/{order['id']}", headers=owner,
                                         json={"payment_status": "received"}))
    await ok(await http_env.client.post(f"{base}/resolve", headers=owner, json={}))
    await ok(await http_env.client.post(f"{base}/close", headers=owner, json={}))
    await ok(await http_env.client.post(f"{base}/reopen", headers=owner))
    await ok(await http_env.client.put(f"{API}/organizations/{tenant.org_id}/tickets/{other.id}/priority",
                                       headers=owner, json={"priority": "low"}))

    timeline = await ok(await http_env.client.get(f"{base}/timeline", headers=owner))
    assert [(e["action"], e["details"]) for e in timeline] == [
        ("ticket_claimed", {"claimed_by_discord_user_id": "700000000000000007"}),
        ("ticket_priority_changed", {"from": "normal", "to": "high"}),
        ("ticket_escalated", {"escalated_to_user_id": str(lead.id)}),
        ("order_created", {"order_number": order["order_number"]}),
        ("order_payment_recorded", {"order_number": order["order_number"], "amount": "200.00", "currency": "EGP",
                                    "method": "other", "payment_status": "received"}),
        ("order_updated", {"order_number": order["order_number"], "changed": ["amount_paid", "payment_status"],
                           "payment_status": "received", "fulfillment_status": "new"}),
        ("ticket_resolved", {}),
        ("ticket_closed", {}),
        ("ticket_reopened", {"was_closed": True}),
    ]
    assert timeline[1]["actor_user_id"] == str(tenant.user.id)
    assert timeline[0]["actor_user_id"] is None  # done in Discord
    assert "secret reason text" not in str(timeline)  # only the listed details

    other_tenant = await http_env.create_tenant("timeline-other")
    await _seed_and_owner(http_env, other_tenant)
    stranger = http_env.bearer(await http_env.login_ok(other_tenant))
    assert (await http_env.client.get(f"{base}/timeline", headers=stranger)).status_code == 403
    missing = f"{API}/organizations/{tenant.org_id}/tickets/01a00000-0000-7000-8000-000000000000/timeline"
    assert (await http_env.client.get(missing, headers=owner)).status_code == 404
