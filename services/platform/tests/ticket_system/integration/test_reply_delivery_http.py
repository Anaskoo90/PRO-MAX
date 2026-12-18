# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Replying to a customer from the website, delivered to Discord by the bot, over real HTTP.

- A public reply written on the website waits as "pending"; an internal note never goes to Discord.
- The bot takes the replies waiting in its servers (each one once, until its lease runs out),
  posts them, and confirms them with the Discord message ID, which shows as "sent".
- A reply the bot can't post, that ran out of attempts, or whose ticket closed ends "failed";
  staff can send a failed reply again.
- Only the bot (its secret) can take or confirm replies, and only from servers linked to the
  ticket's organization.
"""

from __future__ import annotations

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.api_sweep.test_endpoint_sweep_http import _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)
CLAIM = f"{API}/discord/reply-deliveries/claim"


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def _setup(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    return tenant, owner, guild, ticket


async def _post(http_env, tenant, owner, ticket, body: str, *, internal: bool = False) -> dict:
    response = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/messages", headers=owner,
        json={"body": body, "is_internal": internal})
    assert response.status_code == 201, response.text
    return response.json()["data"]


async def _claim(http_env, *guilds: str) -> list[dict]:
    response = await http_env.client.post(CLAIM, headers=_bot(), json={"discord_guild_ids": list(guilds)})
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _statuses(http_env, tenant, owner, ticket) -> dict[str, str | None]:
    response = await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/messages?include_internal=true", headers=owner)
    return {m["body"]: m["delivery_status"] for m in response.json()["data"]}


async def _expire_leases(message_id: str) -> None:
    """Stand-in for the lease running out (a bot that died mid-send)."""
    engine = create_async_engine(DB)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE ticket_system.ticket_messages SET delivery_lease_until = now() - interval '1 second' "
                     "WHERE id = :id"), {"id": message_id})
    finally:
        await engine.dispose()


async def test_a_website_reply_is_posted_by_the_bot_and_confirmed(http_env) -> None:
    tenant, owner, guild, ticket = await _setup(http_env, "reply")
    reply = await _post(http_env, tenant, owner, ticket, "Your order is on its way")
    note = await _post(http_env, tenant, owner, ticket, "Customer seems upset", internal=True)
    assert reply["delivery_status"] == "pending"
    assert note["delivery_status"] is None

    refused = await http_env.client.post(CLAIM, json={"discord_guild_ids": [guild]})
    assert refused.status_code in (401, 403)
    other_tenant, *_ = await _setup(http_env, "reply-other")
    other_guild = await link_guild(DB, other_tenant.org_id, other_tenant.user.id)
    assert await _claim(http_env, other_guild, "999999999999999999") == []  # not this ticket's server

    taken = await _claim(http_env, guild)
    assert [(d["message_id"], d["discord_channel_id"], d["body"]) for d in taken] == [
        (reply["id"], ticket.discord_channel_id, "Your order is on its way")]
    assert taken[0]["author_name"] == "reply"  # the writer's GuildDesk name
    assert await _claim(http_env, guild) == []  # leased: not handed out twice

    sent = await http_env.client.post(
        f"{API}/discord/reply-deliveries/{reply['id']}/sent", headers=_bot(),
        json={"discord_message_id": "1300000000000000001"})
    assert sent.status_code == 200, sent.text
    assert sent.json()["data"]["discord_message_id"] == "1300000000000000001"
    again = await http_env.client.post(
        f"{API}/discord/reply-deliveries/{reply['id']}/sent", headers=_bot(),
        json={"discord_message_id": "1300000000000000001"})
    assert again.status_code == 200  # the bot retrying its confirmation is harmless
    different = await http_env.client.post(
        f"{API}/discord/reply-deliveries/{reply['id']}/sent", headers=_bot(),
        json={"discord_message_id": "1300000000000000002"})
    assert different.status_code == 422

    assert await _statuses(http_env, tenant, owner, ticket) == {
        "Your order is on its way": "sent", "Customer seems upset": None}
    await _expire_leases(reply["id"])
    assert await _claim(http_env, guild) == []  # sent replies are never posted again


async def test_a_reply_the_bot_cannot_post_fails_and_staff_can_send_it_again(http_env) -> None:
    tenant, owner, guild, ticket = await _setup(http_env, "replyfail")
    reply = await _post(http_env, tenant, owner, ticket, "Hello")
    url = f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/messages/{reply['id']}/retry-delivery"

    not_failed = await http_env.client.post(url, headers=owner)
    assert not_failed.status_code == 422  # only a failed reply can be sent again

    assert len(await _claim(http_env, guild)) == 1
    failed = await http_env.client.post(f"{API}/discord/reply-deliveries/{reply['id']}/failed", headers=_bot())
    assert failed.status_code == 204
    assert (await _statuses(http_env, tenant, owner, ticket))["Hello"] == "failed"

    other_tenant, other_owner, *_ = await _setup(http_env, "replyfail-other")
    cross = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/messages/{reply['id']}/retry-delivery",
        headers=other_owner)
    assert cross.status_code in (403, 404)

    retried = await http_env.client.post(url, headers=owner)
    assert retried.status_code == 200, retried.text
    assert retried.json()["data"]["delivery_status"] == "pending"
    assert [d["message_id"] for d in await _claim(http_env, guild)] == [reply["id"]]


async def test_replies_give_up_after_five_attempts_or_when_the_ticket_closes(http_env) -> None:
    tenant, owner, guild, ticket = await _setup(http_env, "replygive")
    reply = await _post(http_env, tenant, owner, ticket, "Attempted")
    for _ in range(5):
        assert [d["message_id"] for d in await _claim(http_env, guild)] == [reply["id"]]
        await _expire_leases(reply["id"])
    assert await _claim(http_env, guild) == []
    assert (await _statuses(http_env, tenant, owner, ticket))["Attempted"] == "failed"

    waiting = await _post(http_env, tenant, owner, ticket, "Too late")
    closed = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/close", headers=owner, json={})
    assert closed.status_code == 200, closed.text
    assert await _claim(http_env, guild) == []
    assert (await _statuses(http_env, tenant, owner, ticket))["Too late"] == "failed"
    # ...but a late confirmation from a bot that did post it still counts.
    late = await http_env.client.post(
        f"{API}/discord/reply-deliveries/{waiting['id']}/sent", headers=_bot(),
        json={"discord_message_id": "1300000000000000099"})
    assert late.status_code == 200
