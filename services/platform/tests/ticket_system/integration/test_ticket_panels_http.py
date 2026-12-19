# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""The bot records the ticket panels it posts; the website lists them (setup guide step)."""

from __future__ import annotations

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def test_posted_panels_are_recorded_for_the_servers_organization_only(http_env) -> None:
    tenant = await http_env.create_tenant("panel")
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    listed = f"{API}/organizations/{tenant.org_id}/ticket-panels"
    assert (await http_env.client.get(listed, headers=owner)).json()["data"] == []

    body = {"discord_channel_id": "555", "discord_message_id": "9000000000000001", "posted_by_discord_user_id": "42"}
    no_secret = await http_env.client.post(f"{API}/discord/guilds/{guild}/ticket-panels", json=body)
    assert no_secret.status_code in (401, 403)
    unlinked = await http_env.client.post(f"{API}/discord/guilds/999999999999/ticket-panels", headers=_bot(), json=body)
    assert unlinked.status_code == 422
    for _ in range(2):  # the same message twice is kept once
        posted = await http_env.client.post(f"{API}/discord/guilds/{guild}/ticket-panels", headers=_bot(), json=body)
        assert posted.status_code == 204, posted.text

    panels = (await http_env.client.get(listed, headers=owner)).json()["data"]
    assert [(p["discord_guild_id"], p["discord_channel_id"], p["discord_message_id"]) for p in panels] == [
        (guild, "555", "9000000000000001")]

    other = await http_env.create_tenant("panel-other")
    await _seed_and_owner(http_env, other)
    rival = http_env.bearer(await http_env.login_ok(other))
    assert (await http_env.client.get(f"{API}/organizations/{other.org_id}/ticket-panels", headers=rival)).json()[
        "data"] == []
    assert (await http_env.client.get(listed, headers=rival)).status_code == 403
