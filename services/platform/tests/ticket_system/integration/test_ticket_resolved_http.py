# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""The Resolved ticket status over real HTTP and a real database.

- Staff resolve a ticket from the web and reopen it; a claimed ticket reopens as claimed.
- A plain member (no ticket:claim) cannot resolve; another organization's ticket is 404.
- The bot resolves and reopens with its secret only; a resolved ticket can still be closed,
  and a closed one cannot be resolved again (422).
- A resolved ticket stays active: the bot's active-tickets checkpoint still lists it.
"""

from __future__ import annotations

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)
STAFF = "900000000000000777"


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def _owner_with_ticket(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    await _seed_and_owner(http_env, tenant)
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    headers = http_env.bearer(await http_env.login_ok(tenant))
    return tenant, guild, ticket, headers


async def test_staff_resolve_and_reopen_from_the_web(http_env) -> None:
    tenant, _guild, ticket, headers = await _owner_with_ticket(http_env, "resolve-web")
    base = f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}"

    resolved = await http_env.client.post(f"{base}/resolve", headers=headers)
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()["data"]
    assert body["status"] == "resolved"
    assert body["resolved_by_user_id"] == str(tenant.user.id) and body["resolved_at"]

    again = await http_env.client.post(f"{base}/resolve", headers=headers)
    assert again.status_code == 422, again.text

    listed = await http_env.client.get(f"{API}/organizations/{tenant.org_id}/tickets?status=resolved", headers=headers)
    assert [t["id"] for t in listed.json()["data"]] == [str(ticket.id)]

    reopened = await http_env.client.post(f"{base}/reopen", headers=headers)
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["data"]["status"] == "open"
    assert reopened.json()["data"]["resolved_at"] is None


async def test_members_cannot_resolve_and_other_orgs_get_404(http_env) -> None:
    tenant, _guild, ticket, _headers = await _owner_with_ticket(http_env, "resolve-perm")
    member = await _add_member(http_env, tenant, "plain")
    login = await http_env.client.post(
        f"{API}/auth/login", json={"org_slug": tenant.slug, "email": str(member.email), "password": PASSWORD}
    )
    member_headers = http_env.bearer(login.json())
    denied = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/resolve", headers=member_headers
    )
    assert denied.status_code == 403, denied.text

    other, _g, _t, other_headers = await _owner_with_ticket(http_env, "resolve-other")
    foreign = await http_env.client.post(
        f"{API}/organizations/{other.org_id}/tickets/{ticket.id}/resolve", headers=other_headers
    )
    assert foreign.status_code == 404, foreign.text


async def test_bot_resolves_reopens_to_claimed_then_closes(http_env) -> None:
    _tenant, guild, ticket, _headers = await _owner_with_ticket(http_env, "resolve-bot")
    tickets = f"{API}/discord/tickets/{ticket.id}"

    no_secret = await http_env.client.post(f"{tickets}/resolve", json={"resolved_by_discord_user_id": STAFF})
    assert no_secret.status_code in (401, 403), no_secret.text

    claim = await http_env.client.post(f"{tickets}/claim", json={"claimant_discord_user_id": STAFF}, headers=_bot())
    assert claim.status_code == 200, claim.text

    resolved = await http_env.client.post(
        f"{tickets}/resolve", json={"resolved_by_discord_user_id": STAFF}, headers=_bot()
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["data"]["resolved_by_discord_user_id"] == STAFF

    active = await http_env.client.get(f"{API}/discord/guilds/{guild}/active-tickets", headers=_bot())
    assert active.status_code == 200, active.text
    assert str(ticket.id) in active.text

    reopened = await http_env.client.post(f"{tickets}/reopen", headers=_bot())
    assert reopened.json()["data"]["status"] == "claimed"
    assert reopened.json()["data"]["claimed_by_discord_user_id"] == STAFF

    await http_env.client.post(f"{tickets}/resolve", json={"resolved_by_discord_user_id": STAFF}, headers=_bot())
    closed = await http_env.client.post(f"{tickets}/close", json={"closed_by_discord_user_id": STAFF}, headers=_bot())
    assert closed.status_code == 200, closed.text
    assert closed.json()["data"]["status"] == "closed"

    late = await http_env.client.post(f"{tickets}/resolve", json={"resolved_by_discord_user_id": STAFF}, headers=_bot())
    assert late.status_code == 422, late.text
