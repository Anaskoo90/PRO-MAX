"""TicketMessageSync: retry, permanent refusal, backfill around the checkpoint, and recovery."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import discord

from discord_bot.services.api_client import (
    ActiveTicketsResult,
    ActiveTicketSyncState,
    ArchivedIdsResult,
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
    # What the archive holds; archived_ids answers per history page from these.
    api.held_messages, api.held_attachments = set(), set()

    async def archived_ids(*, discord_channel_id, message_ids, attachment_ids):
        assert len(message_ids) <= 100  # one Discord history page at a time
        return ArchivedIdsResult(ok=True, message_ids=frozenset(api.held_messages & set(message_ids)),
                                 attachment_ids=frozenset(api.held_attachments & set(attachment_ids)))

    api.archived_ids = AsyncMock(side_effect=archived_ids)
    return api


def _ticket(api, last_id, *, messages=(), attachments=()) -> ActiveTicketSyncState:
    api.held_messages |= set(messages)
    api.held_attachments |= set(attachments)
    return ActiveTicketSyncState(ticket_id="t", discord_channel_id="222", last_discord_message_id=last_id)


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


def _snowflake(ms_since_2026: int) -> int:
    """A real-looking Discord ID for a moment `ms_since_2026` milliseconds after 2026-01-01."""
    return (1767225600000 + ms_since_2026 - 1420070400000) << 22


HOUR_MS = 60 * 60 * 1000


async def test_backfill_looks_back_six_hours_before_the_checkpoint_and_skips_what_is_archived() -> None:
    api = _api()
    checkpoint = _snowflake(10 * HOUR_MS)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True,
        tickets=[_ticket(api, str(checkpoint), messages={str(checkpoint)})],
    )
    newer_a, newer_b = checkpoint + 1, checkpoint + 3
    guild, channel = _guild_with_channel(
        [_message(checkpoint), _message(newer_a), _message(checkpoint + 2, bot=True), _message(newer_b)]
    )

    replayed = await _sync(api).backfill_guild(guild)

    assert replayed == 2
    assert channel.calls["after"].id == _snowflake(4 * HOUR_MS) and channel.calls["oldest_first"] is True
    assert channel.calls["limit"] is None  # reads to the present, not just the first 1000
    sent = [call.kwargs["discord_message_id"] for call in api.add_ticket_message_by_channel.await_args_list]
    assert sent == [str(newer_a), str(newer_b)]
    assert all(call.kwargs["sent_at"] is not None for call in api.add_ticket_message_by_channel.await_args_list)


async def test_backfill_recovers_a_message_that_failed_while_a_later_one_succeeded() -> None:
    """The checkpoint is the newest archived message; a gap behind it must still be filled."""
    api = _api()
    first, missed, later = _snowflake(HOUR_MS), _snowflake(HOUR_MS + 1000), _snowflake(HOUR_MS + 2000)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True,
        tickets=[_ticket(api, str(later), messages={str(first), str(later)})],
    )
    guild, _ = _guild_with_channel([_message(first), _message(missed), _message(later)])

    assert await _sync(api).backfill_guild(guild) == 1
    assert [c.kwargs["discord_message_id"] for c in api.add_ticket_message_by_channel.await_args_list] == [str(missed)]


async def test_backfill_uploads_a_missing_attachment_of_an_archived_message_without_resending_its_text() -> None:
    api = _api()
    mid = _snowflake(HOUR_MS)
    saved, lost = _attachment(70), _attachment(71)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True,
        tickets=[_ticket(api, str(mid), messages={str(mid)}, attachments={"70"})],
    )
    guild, _ = _guild_with_channel([_message(mid, "see attached", attachments=[saved, lost])])

    assert await _sync(api).backfill_guild(guild) == 1
    api.add_ticket_message_by_channel.assert_not_awaited()
    api.get_ticket_by_channel.assert_not_awaited()
    saved.read.assert_not_awaited()
    uploads = api.upload_ticket_attachment_by_channel.await_args_list
    assert [c.kwargs["discord_attachment_id"] for c in uploads] == ["71"]


async def test_backfill_does_not_download_a_fully_archived_message_again() -> None:
    api = _api()
    mid = _snowflake(HOUR_MS)
    attachment = _attachment(80)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True,
        tickets=[_ticket(api, str(mid), messages={str(mid)}, attachments={"80"})],
    )
    guild, _ = _guild_with_channel([_message(mid, attachments=[attachment])])

    assert await _sync(api).backfill_guild(guild) == 0
    attachment.read.assert_not_awaited()
    api.upload_ticket_attachment_by_channel.assert_not_awaited()


async def test_an_attachment_refused_for_good_is_not_downloaded_on_every_pass() -> None:
    api = _api()
    mid = _snowflake(HOUR_MS)
    attachment = _attachment(90)
    api.upload_ticket_attachment_by_channel.return_value = TicketAttachmentResult(ok=False, retryable=False)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True,
        tickets=[_ticket(api, str(mid), messages={str(mid)})],
    )
    guild, _ = _guild_with_channel([_message(mid, attachments=[attachment])])
    sync = _sync(api)

    await sync.backfill_guild(guild)
    await sync.backfill_guild(guild)

    assert attachment.read.await_count == 1
    assert api.upload_ticket_attachment_by_channel.await_count == 1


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


async def test_backfill_reads_past_a_thousand_messages_and_checks_one_page_at_a_time() -> None:
    """A busy ticket: 1000 bot messages then 250 member messages after the checkpoint. All of the
    member messages are reached, and the archive is asked about them in pages of at most 100."""
    api = _api()
    checkpoint = _snowflake(HOUR_MS)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(
        ok=True, tickets=[_ticket(api, str(checkpoint), messages={str(checkpoint)})])
    bots = [_message(checkpoint + i, bot=True) for i in range(1, 1001)]
    members = [_message(checkpoint + 1000 + i) for i in range(1, 251)]
    api.held_messages |= {str(m.id) for m in members[:30]}  # some were archived live
    guild, _ = _guild_with_channel([_message(checkpoint), *bots, *members])

    assert await _sync(api).backfill_guild(guild) == 220
    pages = [len(c.kwargs["message_ids"]) for c in api.archived_ids.await_args_list]
    assert pages == [100, 100, 51]  # the checkpoint message plus 250, never bot messages


async def test_a_failed_page_check_replays_nothing_and_leaves_the_page_to_the_next_pass() -> None:
    api = _api()
    api.archived_ids = AsyncMock(return_value=ArchivedIdsResult(ok=False, error_message="down"))
    attachment = _attachment(5)
    api.list_active_tickets_for_sync.return_value = ActiveTicketsResult(ok=True, tickets=[_ticket(api, None)])
    guild, _ = _guild_with_channel([_message(1, attachments=[attachment])])

    assert await _sync(api).backfill_guild(guild) == 0
    attachment.read.assert_not_awaited()
    api.add_ticket_message_by_channel.assert_not_awaited()


async def test_writing_in_a_closed_ticket_gets_one_notice_instead_of_silence() -> None:
    api = MagicMock()
    api.add_ticket_message_by_channel = AsyncMock(return_value=CLOSED)
    sync = TicketMessageSync(api, retry_delays=(), sleep=AsyncMock())
    first, second = _message(1, "still there?"), _message(2, "hello?")
    for m in (first, second):
        m.channel.name = "closed-support-mo"
        m.channel.send = AsyncMock()
    second.channel = first.channel

    await sync.sync_message(first)
    await sync.sync_message(second)

    first.channel.send.assert_awaited_once()
    assert "This ticket is closed" in first.channel.send.call_args.args[0]


async def test_open_ticket_refusals_and_replays_send_no_notice() -> None:
    api = MagicMock()
    api.add_ticket_message_by_channel = AsyncMock(return_value=CLOSED)
    sync = TicketMessageSync(api, retry_delays=(), sleep=AsyncMock())
    open_channel, replayed = _message(1), _message(2)
    open_channel.channel.name = "support-mo"
    replayed.channel.name = "closed-support-mo"
    for m in (open_channel, replayed):
        m.channel.send = AsyncMock()

    await sync.sync_message(open_channel)
    await sync.sync_message(replayed, replay=True)

    open_channel.channel.send.assert_not_awaited()
    replayed.channel.send.assert_not_awaited()


def _names():
    from discord_bot.services.name_reporter import NameReporter

    reporter = MagicMock(spec=NameReporter)
    reporter.seen = AsyncMock()
    return reporter


async def test_names_are_kept_only_for_people_who_write_in_ticket_channels() -> None:
    api = _api()
    names = _names()
    sync = TicketMessageSync(api, retry_delays=(0,), sleep=AsyncMock(), name_reporter=names)

    api.add_ticket_message_by_channel.return_value = TicketMessageResult(ok=False, not_a_ticket_channel=True)
    await sync.sync_message(_message(1, channel_id=999))  # general chat
    names.seen.assert_not_awaited()

    api.get_ticket_by_channel.return_value = TicketResult(ok=False, error_message="not a ticket")
    await sync.sync_message(_message(2, content="", attachments=[_attachment(5)], channel_id=999))
    names.seen.assert_not_awaited()

    api.add_ticket_message_by_channel.return_value = OK
    message = _message(3)
    await sync.sync_message(message)  # a ticket channel
    names.seen.assert_awaited_once_with(message.guild, message.author)


async def test_a_replayed_message_reports_no_name() -> None:
    api = _api()
    names = _names()
    sync = TicketMessageSync(api, retry_delays=(0,), sleep=AsyncMock(), name_reporter=names)
    await sync.sync_message(_message(4), replay=True)
    names.seen.assert_not_awaited()
