# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Bot message sync over real HTTP: the API side of retry and backfill.

- Replaying the same Discord message is idempotent: one stored message.
- A replayed message keeps Discord's send time, bounded by the ticket's creation and now, so the
  transcript stays in order after an outage.
- The active-tickets checkpoint lists each open ticket with its newest archived Discord message
  and the Discord message and attachment IDs it holds, only for the guild's current
  organization, and only with the bot secret.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def _linked_ticket(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    return tenant, guild, ticket


def _post(http_env, ticket, message_id: str, body: str, sent_at: datetime | None = None):
    payload = {"body": body, "author_discord_user_id": "900000000000000001", "discord_message_id": message_id}
    if sent_at is not None:
        payload["sent_at"] = sent_at.isoformat()
    return http_env.client.post(
        f"{API}/discord/tickets/by-channel/{ticket.discord_channel_id}/messages", json=payload, headers=_bot()
    )


async def _messages(http_env, ticket) -> list[dict]:
    response = await http_env.client.get(f"{API}/discord/tickets/{ticket.id}/messages", headers=_bot())
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_replaying_a_message_stores_it_once(http_env) -> None:
    _tenant, _guild, ticket = await _linked_ticket(http_env, "replay")

    first = await _post(http_env, ticket, "1300000000000000001", "hello")
    again = await _post(http_env, ticket, "1300000000000000001", "hello")

    assert first.status_code == 201, first.text
    assert again.status_code == 201, again.text
    assert [m["discord_message_id"] for m in await _messages(http_env, ticket)] == ["1300000000000000001"]


async def test_replayed_messages_keep_their_discord_order(http_env) -> None:
    _tenant, _guild, ticket = await _linked_ticket(http_env, "order")
    await asyncio.sleep(0.6)  # both send times lie between the ticket's creation and now
    base = ticket.created_at

    # Message 2 arrives live; message 1 is replayed later with its original (earlier) time.
    await _post(http_env, ticket, "1300000000000000020", "second", sent_at=base + timedelta(milliseconds=400))
    await _post(http_env, ticket, "1300000000000000010", "first", sent_at=base + timedelta(milliseconds=200))

    assert [m["body"] for m in await _messages(http_env, ticket)] == ["first", "second"]


async def test_sent_at_cannot_predate_the_ticket_or_lie_in_the_future(http_env) -> None:
    _tenant, _guild, ticket = await _linked_ticket(http_env, "bounds")

    old = await _post(http_env, ticket, "1300000000000000030", "old", sent_at=datetime(2001, 1, 1, tzinfo=UTC))
    future = await _post(
        http_env, ticket, "1300000000000000040", "future", sent_at=datetime.now(UTC) + timedelta(days=30)
    )

    created = datetime.fromisoformat(old.json()["data"]["created_at"])
    assert created >= ticket.created_at - timedelta(seconds=1)
    assert datetime.fromisoformat(future.json()["data"]["created_at"]) <= datetime.now(UTC) + timedelta(seconds=5)


async def test_the_checkpoint_lists_active_tickets_with_their_newest_message(http_env) -> None:
    tenant, guild, ticket = await _linked_ticket(http_env, "ckpt")
    empty = await make_ticket(DB, tenant.org_id, guild_id=guild, title="no messages yet")
    await _post(http_env, ticket, "1300000000000000002", "a")
    await _post(http_env, ticket, "1300000000000000011", "b")  # numerically newest
    await _post(http_env, ticket, "1300000000000000009", "c")
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
    uploaded = await http_env.client.post(
        f"{API}/discord/tickets/by-channel/{ticket.discord_channel_id}/attachments",
        data={"uploaded_by_discord_user_id": "900000000000000001", "discord_attachment_id": "1400000000000000077"},
        files={"file": ("shot.png", png, "image/png")},
        headers=_bot(),
    )
    assert uploaded.status_code == 201, uploaded.text

    response = await http_env.client.get(f"{API}/discord/guilds/{guild}/active-tickets", headers=_bot())

    assert response.status_code == 200, response.text
    by_channel = {row["discord_channel_id"]: row for row in response.json()["data"]}
    assert by_channel[ticket.discord_channel_id]["last_discord_message_id"] == "1300000000000000011"
    assert by_channel[empty.discord_channel_id]["last_discord_message_id"] is None
    assert sorted(by_channel[ticket.discord_channel_id]["archived_discord_message_ids"]) == [
        "1300000000000000002", "1300000000000000009", "1300000000000000011",
    ]
    assert by_channel[ticket.discord_channel_id]["archived_discord_attachment_ids"] == ["1400000000000000077"]
    assert by_channel[empty.discord_channel_id]["archived_discord_message_ids"] == []
    assert by_channel[empty.discord_channel_id]["archived_discord_attachment_ids"] == []


async def test_the_checkpoint_needs_the_bot_secret(http_env) -> None:
    _tenant, guild, _ticket = await _linked_ticket(http_env, "ckptauth")

    response = await http_env.client.get(f"{API}/discord/guilds/{guild}/active-tickets")

    assert response.status_code == 401, response.text


async def test_the_checkpoint_never_shows_another_guilds_tickets(http_env) -> None:
    _a, guild_a, ticket_a = await _linked_ticket(http_env, "ckpta")
    _b, guild_b, _ticket_b = await _linked_ticket(http_env, "ckptb")

    response = await http_env.client.get(f"{API}/discord/guilds/{guild_b}/active-tickets", headers=_bot())

    channels = {row["discord_channel_id"] for row in response.json()["data"]}
    assert ticket_a.discord_channel_id not in channels
    unlinked = await http_env.client.get(f"{API}/discord/guilds/999999999999999999/active-tickets", headers=_bot())
    assert unlinked.status_code in (403, 404, 422), unlinked.text  # 422 = guild not linked, as on every bot route
    assert guild_a != guild_b


async def test_attachments_are_served_only_to_the_owning_organization_and_never_inline(http_env) -> None:
    from tests.mvp_harness import Grants

    owner, _guild, ticket = await _linked_ticket(http_env, "attown")
    attach_url = f"{API}/discord/tickets/by-channel/{ticket.discord_channel_id}/attachments"
    html = await http_env.client.post(
        attach_url,
        data={"uploaded_by_discord_user_id": "900000000000000001", "discord_attachment_id": "1400000000000000002"},
        files={"file": ("page.html", b"<script>alert(1)</script>", "text/html")},
        headers=_bot(),
    )
    assert html.status_code == 422, html.text  # active content types are refused outright
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
    upload = await http_env.client.post(
        attach_url,
        data={"uploaded_by_discord_user_id": "900000000000000001", "discord_attachment_id": "1400000000000000001"},
        files={"file": ("receipt.png", png, "image/png")},
        headers=_bot(),
    )
    assert upload.status_code == 201, upload.text
    attachment_id = upload.json()["data"]["id"]
    grants = Grants(http_env)
    try:
        own = await grants.grant_and_login(owner, [("ticket", "read")])
        url = f"{API}/organizations/{owner.org_id}/tickets/{ticket.id}/attachments/{attachment_id}/content"
        mine = await http_env.client.get(url, headers=own)
        assert mine.status_code == 200, mine.text
        assert mine.headers["content-disposition"].startswith("attachment;")
        assert mine.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in mine.headers["content-security-policy"]

        intruder = await http_env.create_tenant("attother")
        theirs = await grants.grant_and_login(intruder, [("ticket", "read")])
        for org in (intruder.org_id, owner.org_id):
            stolen = await http_env.client.get(
                f"{API}/organizations/{org}/tickets/{ticket.id}/attachments/{attachment_id}/content", headers=theirs
            )
            assert stolen.status_code in (403, 404), stolen.text
            assert png[:8] not in stolen.content
        malformed = await http_env.client.get(
            f"{API}/organizations/{owner.org_id}/tickets/{ticket.id}/attachments/not-a-uuid/content", headers=own
        )
        assert malformed.status_code == 404
    finally:
        await grants.cleanup()
