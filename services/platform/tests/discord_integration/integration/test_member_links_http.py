# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Linking a member's Discord account to their GuildDesk account, over real HTTP.

- A member gets a one-time code on the website; the bot completes it from a server linked to the
  same organization; everyone in the organization can then see who is who.
- A code works once, only from that organization's server, and a Discord account belongs to one
  member per organization.
- A member can unlink themselves; unlinking someone else needs discord:manage_integration.
"""

from __future__ import annotations

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)
MO, SARA = "910000000000000001", "910000000000000002"


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def _org_with_member(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    member = await _add_member(http_env, tenant, "staff")
    login = await http_env.client.post(
        f"{API}/auth/login", json={"org_slug": tenant.slug, "email": str(member.email), "password": PASSWORD})
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    return tenant, owner, member, http_env.bearer(login.json()), guild


async def _code(http_env, org_id, headers) -> str:
    response = await http_env.client.post(f"{API}/organizations/{org_id}/discord/member-link-code", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert body["command"] == f"/link-account code:{body['code']}"
    return body["code"]


async def _complete(http_env, code: str, guild: str, discord_user_id: str):
    return await http_env.client.post(f"{API}/discord/member-links", headers=_bot(), json={
        "code": code, "discord_guild_id": guild, "discord_user_id": discord_user_id})


async def test_a_member_links_their_discord_account_once(http_env) -> None:
    tenant, owner, member, member_h, guild = await _org_with_member(http_env, "mlink")
    code = await _code(http_env, tenant.org_id, member_h)

    no_secret = await http_env.client.post(f"{API}/discord/member-links", json={
        "code": code, "discord_guild_id": guild, "discord_user_id": MO})
    assert no_secret.status_code in (401, 403)

    linked = await _complete(http_env, code.lower(), guild, MO)  # typed in lower case still works
    assert linked.status_code == 200, linked.text
    assert linked.json()["data"]["user_id"] == str(member.id)

    again = await _complete(http_env, code, guild, MO)
    assert again.status_code == 422 and "invalid" in again.text

    listed = await http_env.client.get(f"{API}/organizations/{tenant.org_id}/discord/member-links", headers=owner)
    assert [(x["user_id"], x["discord_user_id"]) for x in listed.json()["data"]] == [(str(member.id), MO)]

    # Linking again replaces the member's Discord account; the old one is free again.
    relinked = await _complete(http_env, await _code(http_env, tenant.org_id, member_h), guild, SARA)
    assert relinked.status_code == 200
    listed = await http_env.client.get(f"{API}/organizations/{tenant.org_id}/discord/member-links", headers=member_h)
    assert [x["discord_user_id"] for x in listed.json()["data"]] == [SARA]


async def test_one_member_per_discord_account_and_only_from_the_right_server(http_env) -> None:
    tenant, owner, member, member_h, guild = await _org_with_member(http_env, "mlink-rules")
    assert (await _complete(http_env, await _code(http_env, tenant.org_id, member_h), guild, MO)).status_code == 200

    taken = await _complete(http_env, await _code(http_env, tenant.org_id, owner), guild, MO)
    assert taken.status_code == 422 and "already linked" in taken.text

    other, other_owner, _m, _mh, other_guild = await _org_with_member(http_env, "mlink-other")
    wrong_server = await _complete(http_env, await _code(http_env, tenant.org_id, owner), other_guild, SARA)
    assert wrong_server.status_code == 422 and "isn't linked" in wrong_server.text

    # The same Discord account can be linked in another organization.
    assert (await _complete(http_env, await _code(http_env, other.org_id, other_owner), other_guild, MO)).status_code == 200
    # And nobody sees another organization's links.
    peek = await http_env.client.get(f"{API}/organizations/{tenant.org_id}/discord/member-links", headers=other_owner)
    assert peek.status_code == 403


async def test_unlinking_yourself_or_as_a_manager(http_env) -> None:
    tenant, owner, member, member_h, guild = await _org_with_member(http_env, "mlink-unlink")
    await _complete(http_env, await _code(http_env, tenant.org_id, member_h), guild, MO)
    await _complete(http_env, await _code(http_env, tenant.org_id, owner), guild, SARA)
    links = f"{API}/organizations/{tenant.org_id}/discord/member-links"

    denied = await http_env.client.delete(f"{links}/{tenant.user.id}", headers=member_h)
    assert denied.status_code == 403
    assert (await http_env.client.delete(f"{links}/{member.id}", headers=member_h)).status_code == 204
    assert (await http_env.client.delete(f"{links}/{tenant.user.id}", headers=owner)).status_code == 204
    assert (await http_env.client.get(links, headers=owner)).json()["data"] == []
