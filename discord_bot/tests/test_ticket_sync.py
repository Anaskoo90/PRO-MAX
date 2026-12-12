"""TicketMessageSync: retry, permanent refusal, backfill from the checkpoint, and recovery."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import discord

from discord_bot.services.api_client import (
    ActiveTicketsResult,
    ActiveTicketSyncState,
    TicketAttachmentResult,
    TicketData,
    TicketMessageResult,
    TicketResult,
)
from discord_bot.services.ticket_sync import TicketMessageSync

OK = TicketMessageResult(ok=True)
DOWN = TicketMessageResult(ok=False, error_message="Could not reach the GuildDesk API", retryable=True)
CLOSED = TicketMessageResult(ok=False, error_message="closed", retryable=False)


def _message(mid: int, content: str = "hi", *, bot: bool = False, attachments=None, channel_id: int = 222):
    message = MagicMock(spec=discord.Message)
    message.id = mid
    message.content = content
    message.guild = MagicMock(spec=discord.Guild)
    message.author = MagicMock()
    message.author.bot = bot
    message.author.id = 333
    message.channel = MagicMock()
    message.channel.id = channel_id
    message.created_at = datetime(2026, 12, 12, 10, 0, mid % 60, tzinfo=UTC)
    message.attachments = attachments or []
    return message


def _attachment(aid: int, *, data: bytes = b"png", fail: bool = False):
    attachment = MagicMock()
    attachment.id = aid
    attachment.size = len(data)
    attachment.filename = "shot.png"
    attachment.content_type = "image/png"
    attachment.read = AsyncMock(side_effect=discord.HTTPException(MagicMock(), "gone") if fail else None,
                                return_value=data)
    return attachment


def _api():
    api = MagicMock()
    api.add_ticket_message_by_channel = AsyncMock(return_value=OK)
    api.upload_ticket_attachment_by_channel = AsyncMock(return_value=TicketAttachmentResult(ok=True))
    api.get_ticket_by_channel = AsyncMock(
        return_value=TicketResult(ok=True, ticket=TicketData(
            id="t", ticket_number=1, discord_channel_id="222", title="Help", status="open",
            claimed_by_discord_user_id=None))
    )
    api.list_active_tickets_for_sync = AsyncMock()
    return api


def _sync(api):
    return TicketMessageSync(api, retry_delays=(0, 0, 0), sleep=AsyncMock())


async def test_a_transient_failure_is_retried_until_it_succeeds() -> None:
    api = _api()
    api.add_ticket_message_by_channel.side_effect = [DOWN, DOWN, OK]

    outcome = await _sync(api).sync_message(_message(1))

    assert outcome.complete
    assert api.add_ticket_message_by_channel.await_count == 3


async def test_retries_stop_after_the_last_delay_and_leave_it_to_backfill() -> None:
    api = _api()
    api.add_ticket_message_by_channel.return_value = DOWN

    outcome = await _sync(api).sync_message(_message(1))

    assert not outcome.complete
    assert api.add_ticket_message_by_channel.await_count == 4  # first try + 3 retries


async def test_a_permanent_refusal_is_not_retried() -> None:
    api = _api()
    api.add_ticket_message_by_channel.return_value = CLOSED

    outcome = await _sync(api).sync_message(_message(1))

    assert outcome.complete
    assert api.add_ticket_message_by_channel.await_count == 1


async def test_live_messages_send_no_time_and_replays_send_discords_time() -> None:
    api = _api()
    sync = _sync(api)
    message = _message(7)

    await sync.sync_message(message)
    await sync.sync_message(message, replay=True)

    first, second = api.add_ticket_message_by_channel.await_args_list
    assert first.kwargs["sent_at"] is None
    assert second.kwargs["sent_at"] == message.created_at


async def test_a_failed_attachment_download_marks_the_message_incomplete() -> None:
    api = _api()

    outcome = await _sync(api).sync_message(_message(1, attachments=[_attachment(9, fail=True)]))

    assert not outcome.complete
    api.upload_ticket_attachment_by_channel.assert_not_awaited()


async def test_a_transient_attachment_upload_failure_is_retried() -> None:
    api = _api()
    down = TicketAttachmentResult(ok=False, error_message="down", retryable=True)
    api.upload_ticket_attachment_by_channel.side_effect = [down, TicketAttachmentResult(ok=True)]

    outcome = await _sync(api).sync_message(_message(1, attachments=[_attachment(9)]))

    assert outcome.complete
    assert api.upload_ticket_attachment_by_channel.await_count == 2


def _guild_with_channel(history: list) -> tuple[MagicMock, MagicMock]:
    channel = MagicMock()
    calls = {}

    def _history(**kwargs):
        calls.update(kwargs)

        async def gen():
            for message in history:
                yield message

        return gen()

    channel.history = _history
    channel.calls = calls
    guild = MagicMock(spec=discord.Guild)
    guild.id = 111
    guild.get_channel = MagicMock(return_value=channel)
    return guild, channel


async def test_backfill_replays_from_just_after_the_checkpoint_and_skips_bots() -> None:
    api = _api()
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True, tickets=[ActiveTicketSyncState(ticket_id="t", discord_channel_id="222", last_discord_message_id="50")]
    )
    guild, channel = _guild_with_channel([_message(51), _message(52, bot=True), _message(53)])

    replayed = await _sync(api).backfill_guild(guild)

    assert replayed == 2
    assert channel.calls["after"].id == 50 and channel.calls["oldest_first"] is True
    sent = [call.kwargs["discord_message_id"] for call in api.add_ticket_message_by_channel.await_args_list]
    assert sent == ["51", "53"]
    assert all(call.kwargs["sent_at"] is not None for call in api.add_ticket_message_by_channel.await_args_list)


async def test_backfill_reads_the_whole_channel_when_nothing_is_archived_yet() -> None:
    api = _api()
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True, tickets=[ActiveTicketSyncState(ticket_id="t", discord_channel_id="222", last_discord_message_id=None)]
    )
    guild, channel = _guild_with_channel([_message(1)])

    await _sync(api).backfill_guild(guild)

    assert channel.calls["after"] is None


async def test_outage_then_backfill_recovers_the_missed_message_and_attachment() -> None:
    """D8 and D10 end to end at the bot level: the API is down for a message with an attachment;
    the live attempt gives up after retrying, and the next backfill pass archives both."""
    api = _api()
    sync = _sync(api)
    attachment = _attachment(77)
    missed = _message(60, "while the API was down", attachments=[attachment])
    api.add_ticket_message_by_channel.return_value = DOWN
    api.upload_ticket_attachment_by_channel.return_value = TicketAttachmentResult(ok=False, retryable=True)

    live = await sync.sync_message(missed)
    assert not live.complete

    api.add_ticket_message_by_channel.return_value = OK
    api.upload_ticket_attachment_by_channel.return_value = TicketAttachmentResult(ok=True)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True, tickets=[ActiveTicketSyncState(ticket_id="t", discord_channel_id="222", last_discord_message_id="59")]
    )
    guild, _channel = _guild_with_channel([missed])
    await sync.backfill_guild(guild)

    assert api.add_ticket_message_by_channel.await_args_list[-1].kwargs["discord_message_id"] == "60"
    assert api.upload_ticket_attachment_by_channel.await_args_list[-1].kwargs["discord_attachment_id"] == "77"


async def test_a_failed_checkpoint_skips_the_guild_without_raising() -> None:
    api = _api()
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(ok=False, error_message="down")
    guild, _ = _guild_with_channel([])

    assert await _sync(api).backfill_guild(guild) == 0


async def test_overlapping_backfill_passes_do_not_run_twice() -> None:
    api = _api()
    gate = asyncio.Event()

    async def slow_checkpoint(**_):
        await gate.wait()
        return ActiveTicketsResult(ok=True, tickets=[])

    api.list_active_tickets_for_sync.side_effect = slow_checkpoint
    sync = _sync(api)
    guild, _ = _guild_with_channel([])

    first = asyncio.create_task(sync.backfill_all([guild]))
    await asyncio.sleep(0)
    second = await sync.backfill_all([guild])
    gate.set()
    await first

    assert second == 0
    assert api.list_active_tickets_for_sync.await_count == 1
