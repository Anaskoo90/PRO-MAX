# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Support pipeline monitoring over real HTTP: the bot's heartbeat, the status managers see,
and the owners' alerts when the bot stops or replies get stuck (once each, and when they clear)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from app.main import discord_integration_module, ticket_system_module
from app.platform_core.configuration.settings import get_settings
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application import ticket_messages

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def test_the_bot_heartbeat_status_and_alerts(http_env) -> None:
    tenant = await http_env.create_tenant("ops")
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    status_url = f"{API}/organizations/{tenant.org_id}/ops/status"
    monitor = ticket_system_module.ops_monitor_service

    async def status():
        response = await http_env.client.get(status_url, headers=owner)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    async def bot_polls():
        ticket_messages._LAST_BEAT.clear()  # each poll writes a heartbeat in this test
        response = await http_env.client.post(f"{API}/discord/reply-deliveries/claim", headers=_bot(),
                                              json={"discord_guild_ids": [guild]})
        assert response.status_code == 200, response.text

    async def subjects():
        inbox = await http_env.client.get(f"{API}/users/me/notifications?page_size=50", headers=owner)
        return [n["subject"] for n in inbox.json()["data"] if n["channel"] == "in_app"]

    assert (await status())["bot_ok"] is None  # no bot yet
    member = await _add_member(http_env, tenant, "plain")
    member_h = http_env.bearer((await http_env.client.post(f"{API}/auth/login", json={
        "org_slug": tenant.slug, "email": str(member.email), "password": PASSWORD})).json())
    assert (await http_env.client.get(status_url, headers=member_h)).status_code == 403

    await bot_polls()
    now = await status()
    assert now["bot_ok"] is True and now["bot_last_seen_at"] and now["replies_waiting"] == 0

    # Six minutes without the bot: one alert, told once.
    later = utcnow() + timedelta(minutes=6)
    assert await monitor.check_all(now=later) >= 1
    await monitor.check_all(now=later + timedelta(minutes=1))
    assert (await subjects()).count("GuildDesk: the Discord bot has stopped") == 1
    assert set((await status())["open_alerts"]) == {"bot_down"}

    # It comes back: the alert closes, with a notice.
    await bot_polls()
    await monitor.check_all(now=utcnow())
    assert "GuildDesk: the Discord bot is back" in await subjects()
    assert (await status())["open_alerts"] == {}

    # A website reply that doesn't reach Discord for six minutes.
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    reply = await http_env.client.post(f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/messages",
                                       headers=owner, json={"body": "Hello"})
    assert reply.status_code == 201
    waiting = await status()
    assert waiting["replies_waiting"] == 1 and waiting["oldest_waiting_since"]
    await bot_polls()  # the bot takes it but never confirms it (as if it couldn't post): still waiting

    soon = utcnow() + timedelta(minutes=6)
    await monitor.check_all(now=soon)
    assert "GuildDesk: replies are waiting to reach Discord" in await subjects()
    assert "replies_stuck" in (await status())["open_alerts"]
