"""Posting website replies in their ticket channels (services/reply_delivery.py)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import httpx

from discord_bot.services.api_client import ReplyDeliveriesResult, ReplyDelivery
from discord_bot.services.reply_delivery import DISCORD_MESSAGE_LIMIT, ReplyDeliverer, format_reply
from discord_bot.tests.test_ticket_api_client import _client as _api_client


def _delivery(body: str = "Your order is on its way", **kw) -> ReplyDelivery:
    return ReplyDelivery(message_id=kw.get("message_id", "m1"), ticket_id="t1",
                         discord_channel_id=kw.get("channel", "555"), body=body, author_name=kw.get("name", "Sara"))


def _api(*deliveries: ReplyDelivery) -> MagicMock:
    api = MagicMock()
    api.claim_reply_deliveries = AsyncMock(return_value=ReplyDeliveriesResult(ok=True, deliveries=list(deliveries)))
    api.confirm_reply_delivery = AsyncMock(return_value=True)
    api.report_reply_delivery_failure = AsyncMock(return_value=True)
    return api


def _channel(*message_ids: int, error: Exception | None = None):
    channel = MagicMock(spec=discord.TextChannel)
    if error is not None:
        channel.send = AsyncMock(side_effect=error)
    else:
        channel.send = AsyncMock(side_effect=[SimpleNamespace(id=i) for i in message_ids])
    return channel


def _client(channel) -> MagicMock:
    client = MagicMock()
    client.get_channel = MagicMock(return_value=channel)
    client.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))
    return client


GUILDS = [SimpleNamespace(id=111)]


def test_a_reply_shows_its_writer_and_is_split_to_fit_discord() -> None:
    assert format_reply(_delivery("Hi", name="Sara *staff*")) == ["**Sara \\*staff\\*** · GuildDesk\nHi"]
    parts = format_reply(_delivery("x" * 4500))
    assert len(parts) == 3 and all(len(p) <= DISCORD_MESSAGE_LIMIT for p in parts)
    assert "".join(parts).count("x") == 4500


async def test_posts_each_waiting_reply_and_confirms_it_with_its_discord_message() -> None:
    api, channel = _api(_delivery()), _channel(9001)
    assert await ReplyDeliverer(api).deliver_once(_client(channel), GUILDS) == 1
    api.claim_reply_deliveries.assert_awaited_once_with(discord_guild_ids=["111"])
    text = channel.send.await_args.args[0]
    assert text.endswith("Your order is on its way") and "Sara" in text
    assert channel.send.await_args.kwargs["allowed_mentions"].everyone is False  # never pings anyone
    api.confirm_reply_delivery.assert_awaited_once_with(message_id="m1", discord_message_id="9001")


async def test_a_long_reply_is_confirmed_with_its_first_message() -> None:
    api, channel = _api(_delivery("y" * 3000)), _channel(1, 2)
    await ReplyDeliverer(api).deliver_once(_client(channel), GUILDS)
    assert channel.send.await_count == 2
    api.confirm_reply_delivery.assert_awaited_once_with(message_id="m1", discord_message_id="1")


async def test_a_channel_that_is_gone_or_closed_to_the_bot_fails_the_reply() -> None:
    api = _api(_delivery())
    client = _client(None)  # not cached, and fetching it says it doesn't exist
    assert await ReplyDeliverer(api).deliver_once(client, GUILDS) == 0
    api.report_reply_delivery_failure.assert_awaited_once_with(message_id="m1")

    api = _api(_delivery())
    channel = _channel(error=discord.Forbidden(MagicMock(status=403), "Missing Access"))
    await ReplyDeliverer(api).deliver_once(_client(channel), GUILDS)
    api.report_reply_delivery_failure.assert_awaited_once_with(message_id="m1")
    api.confirm_reply_delivery.assert_not_awaited()


async def test_a_passing_discord_error_leaves_the_reply_for_the_next_try() -> None:
    api = _api(_delivery())
    channel = _channel(error=discord.HTTPException(MagicMock(status=503), "unavailable"))
    assert await ReplyDeliverer(api).deliver_once(_client(channel), GUILDS) == 0
    api.report_reply_delivery_failure.assert_not_awaited()
    api.confirm_reply_delivery.assert_not_awaited()


async def test_nothing_is_asked_without_servers_or_when_the_api_is_down() -> None:
    api = _api()
    assert await ReplyDeliverer(api).deliver_once(_client(None), []) == 0
    api.claim_reply_deliveries.assert_not_awaited()
    api.claim_reply_deliveries = AsyncMock(return_value=ReplyDeliveriesResult(ok=False, error_message="down"))
    assert await ReplyDeliverer(api).deliver_once(_client(None), GUILDS) == 0


async def test_api_client_reply_delivery_calls() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, bool(request.headers.get("X-GuildDesk-Bot-Secret"))))
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json={"data": [{"message_id": "m1", "ticket_id": "t1",
                                                       "discord_channel_id": "5", "body": "Hi", "author_name": "Sara"}]})
        if request.url.path.endswith("/failed"):
            return httpx.Response(204)
        return httpx.Response(200, json={"data": {}})

    api = _api_client(handler)
    result = await api.claim_reply_deliveries(discord_guild_ids=["111"])
    assert result.ok and result.deliveries == [_delivery("Hi", channel="5")]
    assert await api.confirm_reply_delivery(message_id="m1", discord_message_id="9")
    assert await api.report_reply_delivery_failure(message_id="m1")
    assert [p for p, *_ in seen] == ["/api/v1/discord/reply-deliveries/claim",
                                     "/api/v1/discord/reply-deliveries/m1/sent",
                                     "/api/v1/discord/reply-deliveries/m1/failed"]
    assert all(has_secret for _, has_secret in seen)


async def test_a_reply_to_a_closed_looking_channel_puts_the_channel_back_first() -> None:
    api = _api(_delivery("↩️ This ticket was reopened."))
    channel = _channel(9002)
    channel.name = "closed-support-mo"
    channel.edit = AsyncMock()
    channel.permissions_for = MagicMock(return_value=MagicMock(manage_roles=False))
    channel.id = 555
    restored: list[int] = []
    assert await ReplyDeliverer(api, on_channel_restored=restored.append).deliver_once(_client(channel), GUILDS) == 1
    channel.edit.assert_awaited_once_with(name="support-mo", reason="GuildDesk ticket reopened")
    assert restored == [555]
    api.confirm_reply_delivery.assert_awaited_once_with(message_id="m1", discord_message_id="9002")


async def test_api_client_records_a_posted_panel() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.content))
        return httpx.Response(204)

    assert await _api_client(handler).record_ticket_panel(
        discord_guild_id="111", discord_channel_id="5", discord_message_id="77", posted_by_discord_user_id="9")
    assert seen[0][0] == "/api/v1/discord/guilds/111/ticket-panels"
    assert b'"discord_message_id":"77"' in seen[0][1].replace(b" ", b"")

