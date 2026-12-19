# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Reopening a closed ticket, over real HTTP.

- From the website: the ticket is active again (claimed if someone held it), its close is
  cleared, and a notice waits for the bot, which posts it and restores the channel.
- From Discord (the bot's Reopen button): the same, without a notice (the bot restores the
  channel right away).
- A closed ticket whose channel now belongs to a newer ticket can't be reopened.
"""

from __future__ import annotations

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def _setup(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    return tenant, owner, guild


async def test_a_closed_ticket_reopened_on_the_website_comes_back_with_a_notice_for_discord(http_env) -> None:
    tenant, owner, guild = await _setup(http_env, "reopen")
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    base = f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}"
    claimed = await http_env.client.post(f"{API}/discord/tickets/{ticket.id}/claim", headers=_bot(),
                                         json={"claimant_discord_user_id": "700000000000000007"})
    assert claimed.status_code == 200, claimed.text
    assert (await http_env.client.post(f"{base}/close", headers=owner, json={})).status_code == 200

    reopened = await http_env.client.post(f"{base}/reopen", headers=owner)
    assert reopened.status_code == 200, reopened.text
    data = reopened.json()["data"]
    assert data["status"] == "claimed" and data["claimed_by_discord_user_id"] == "700000000000000007"
    assert data["closed_at"] is None and data["closed_by_user_id"] is None

    messages = (await http_env.client.get(f"{base}/messages", headers=owner)).json()["data"]
    assert [(m["body"].startswith("↩️"), m["delivery_status"]) for m in messages] == [(True, "pending")]
    claim = await http_env.client.post(f"{API}/discord/reply-deliveries/claim", headers=_bot(),
                                       json={"discord_guild_ids": [guild]})
    assert [d["discord_channel_id"] for d in claim.json()["data"]] == [ticket.discord_channel_id]

    again = await http_env.client.post(f"{base}/reopen", headers=owner)
    assert again.status_code == 422  # already active

    audit = (await http_env.client.get(f"{API}/organizations/{tenant.org_id}/audit-logs?page_size=100",
                                       headers=owner)).json()["data"]
    assert [e["metadata"] for e in audit if e["action"] == "ticket_reopened"] == [{"was_closed": True}]


async def test_the_bot_reopens_a_closed_ticket_without_a_notice(http_env) -> None:
    tenant, owner, guild = await _setup(http_env, "reopenbot")
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    assert (await http_env.client.post(f"{API}/discord/tickets/{ticket.id}/close", headers=_bot(),
                                       json={"closed_by_discord_user_id": "700000000000000007"})).status_code == 200
    by_channel = await http_env.client.get(f"{API}/discord/tickets/by-channel/{ticket.discord_channel_id}",
                                           headers=_bot())
    assert by_channel.json()["data"]["status"] == "closed"  # the Reopen button finds it in its closed channel

    reopened = await http_env.client.post(f"{API}/discord/tickets/{ticket.id}/reopen", headers=_bot())
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["data"]["status"] == "open"
    messages = (await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/messages", headers=owner)).json()["data"]
    assert messages == []


async def test_a_closed_ticket_whose_channel_has_a_newer_ticket_stays_closed(http_env) -> None:
    tenant, owner, guild = await _setup(http_env, "reopentaken")
    old = await make_ticket(DB, tenant.org_id, guild_id=guild)
    base = f"{API}/organizations/{tenant.org_id}/tickets"
    assert (await http_env.client.post(f"{base}/{old.id}/close", headers=owner, json={})).status_code == 200
    await make_ticket(DB, tenant.org_id, guild_id=guild, channel_id=old.discord_channel_id)

    refused = await http_env.client.post(f"{base}/{old.id}/reopen", headers=owner)
    assert refused.status_code == 422
    assert "newer ticket" in refused.json()["message"]
    assert (await http_env.client.get(f"{base}/{old.id}", headers=owner)).json()["data"]["status"] == "closed"
