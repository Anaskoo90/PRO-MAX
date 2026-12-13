from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from discord_bot.services.name_reporter import NameReporter, report_names
from discord_bot.services.ticket_sync import TicketMessageSync

GUILD = SimpleNamespace(id=111)


def _user(uid: int, name: str, *, bot: bool = False):
    return SimpleNamespace(id=uid, display_name=name, name=name.lower(), bot=bot)


async def test_names_are_sent_once_and_again_when_they_change_or_after_an_hour() -> None:
    api = MagicMock()
    api.remember_member_names = AsyncMock(return_value=True)
    now = [1000.0]
    reporter = NameReporter(api, clock=lambda: now[0])

    await reporter.seen(GUILD, _user(1, "Mo"), _user(2, "Olivia"), _user(3, "Panda", bot=True))
    api.remember_member_names.assert_awaited_once_with(discord_guild_id="111", names={"1": "Mo", "2": "Olivia"})

    await reporter.seen(GUILD, _user(1, "Mo"))  # unchanged, within the hour: no call
    assert api.remember_member_names.await_count == 1
    await reporter.seen(GUILD, _user(1, "Mo the Great"))  # renamed: sent
    assert api.remember_member_names.await_args.kwargs["names"] == {"1": "Mo the Great"}
    now[0] += 3601
    await reporter.seen(GUILD, _user(2, "Olivia"))  # an hour later: refreshed
    assert api.remember_member_names.await_count == 3


async def test_a_failed_report_is_retried_next_time_and_never_raises() -> None:
    api = MagicMock()
    api.remember_member_names = AsyncMock(side_effect=[RuntimeError("down"), False, True])
    reporter = NameReporter(api)
    await reporter.seen(GUILD, _user(1, "Mo"))
    await reporter.seen(GUILD, _user(1, "Mo"))
    await reporter.seen(GUILD, _user(1, "Mo"))
    assert api.remember_member_names.await_count == 3
    await reporter.seen(GUILD, _user(1, "Mo"))
    assert api.remember_member_names.await_count == 3  # the third one succeeded


async def test_report_names_ignores_bots_without_a_reporter_and_direct_messages() -> None:
    await report_names(MagicMock(), GUILD, _user(1, "Mo"))  # a test double: nothing happens
    api = MagicMock()
    api.remember_member_names = AsyncMock(return_value=True)
    await report_names(NameReporter(api), None, _user(1, "Mo"))
    api.remember_member_names.assert_not_awaited()


async def test_live_ticket_messages_report_the_author_but_replays_do_not() -> None:
    api = MagicMock()
    api.add_ticket_message_by_channel = AsyncMock(return_value=SimpleNamespace(ok=True, not_a_ticket_channel=False, retryable=False))
    api.remember_member_names = AsyncMock(return_value=True)
    sync = TicketMessageSync(api, retry_delays=(), name_reporter=NameReporter(api))
    message = MagicMock()
    message.guild = GUILD
    message.author = _user(5, "Mo")
    message.content = "hello"
    message.attachments = []
    message.id = 77
    message.channel.id = 222

    await sync.sync_message(message)
    api.remember_member_names.assert_awaited_once_with(discord_guild_id="111", names={"5": "Mo"})
    await sync.sync_message(message, replay=True)
    assert api.remember_member_names.await_count == 1
