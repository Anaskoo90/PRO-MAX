"""Per-guild slash-command synchronization (discord_bot/client.py).

Everything Discord-facing is mocked: no bot token is used and nothing connects
to Discord. The real CommandTree is kept so command copying is exercised for
real; only the HTTP-bound `tree.sync` is replaced.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Iterator
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from discord_bot.client import _ENABLED_EXTENSIONS, GuildDeskBot
from discord_bot.config import DiscordBotSettings

EXPECTED_COMMANDS = {
    "ping",
    "guilddesk-setup",
    "guilddesk-status",
    "guilddesk-unlink",
}


def _settings(**overrides) -> DiscordBotSettings:
    values = {
        "environment": "local",
        "discord_bot_token": "test-token-not-real",
        "discord_application_id": 1,
        "api_url": "http://127.0.0.1:8000",
        "platform_service_secret": "dev-only-change-me",
    }
    values.update(overrides)
    return DiscordBotSettings(_env_file=None, **values)


def _http_error(
    status: int = 403, code: int = 50001, text: str = "Missing Access"
) -> discord.HTTPException:
    response = MagicMock()
    response.status = status
    response.reason = text
    return discord.HTTPException(response, {"code": code, "message": text})


def _guild(guild_id: int) -> discord.Object:
    return discord.Object(id=guild_id)


@pytest.fixture(autouse=True)
def _restore_extension_modules() -> Iterator[None]:
    """discord.py's load_extension re-executes each cog module into a brand-new
    module object and swaps it into sys.modules. Left in place, other test
    modules' `patch("discord_bot.cogs.<cog>.<name>")` would silently patch that
    replacement instead of the module their imported classes actually use.
    """
    saved = {name: sys.modules.get(name) for name in _ENABLED_EXTENSIONS}
    yield
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


@pytest.fixture
async def bot(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[GuildDeskBot]:
    instance = GuildDeskBot(_settings())
    instance.tree.sync = AsyncMock(return_value=[])  # type: ignore[method-assign]
    instance.tree.fetch_commands = AsyncMock(return_value=[])  # type: ignore[method-assign]
    monkeypatch.setattr(
        GuildDeskBot, "guilds", property(lambda self: self._test_guilds), raising=False
    )
    instance._test_guilds = []  # type: ignore[attr-defined]
    yield instance
    await instance.api_client.aclose()


def _set_guilds(bot: GuildDeskBot, *guild_ids: int) -> None:
    bot._test_guilds = [_guild(guild_id) for guild_id in guild_ids]  # type: ignore[attr-defined]


def _synced_guild_ids(bot: GuildDeskBot) -> list[int]:
    return [call.kwargs["guild"].id for call in bot.tree.sync.await_args_list]


# --- startup ------------------------------------------------------------


async def test_setup_hook_loads_commands_but_does_not_sync(bot: GuildDeskBot) -> None:
    await bot.setup_hook()

    assert {command.name for command in bot.tree.get_commands()} >= EXPECTED_COMMANDS
    bot.tree.sync.assert_not_awaited()


async def test_configured_guild_id_no_longer_limits_sync_to_a_single_guild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = GuildDeskBot(_settings(discord_guild_id=111))
    bot.tree.sync = AsyncMock(return_value=[])  # type: ignore[method-assign]
    bot.tree.fetch_commands = AsyncMock(return_value=[])  # type: ignore[method-assign]
    monkeypatch.setattr(
        GuildDeskBot,
        "guilds",
        property(lambda self: [_guild(111), _guild(222)]),
        raising=False,
    )
    try:
        await bot.setup_hook()
        await bot.on_ready()
    finally:
        await bot.api_client.aclose()

    assert sorted(_synced_guild_ids(bot)) == [111, 222]


async def test_on_ready_syncs_every_guild_the_bot_is_in(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111, 222, 333)

    await bot.on_ready()

    assert sorted(_synced_guild_ids(bot)) == [111, 222, 333]


async def test_on_ready_with_no_guilds_syncs_nothing(bot: GuildDeskBot) -> None:
    await bot.setup_hook()

    await bot.on_ready()

    bot.tree.sync.assert_not_awaited()


# --- joining a new guild -----------------------------------------------


async def test_joining_a_new_guild_syncs_only_that_guild(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111)
    await bot.on_ready()
    bot.tree.sync.reset_mock()

    await bot.on_guild_join(_guild(222))  # type: ignore[arg-type]

    assert _synced_guild_ids(bot) == [222]


async def test_sync_never_targets_unrelated_guilds_or_the_global_scope(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111, 222)

    await bot.on_ready()
    await bot.on_guild_join(_guild(333))  # type: ignore[arg-type]

    guilds_used = _synced_guild_ids(bot)
    assert sorted(guilds_used) == [111, 222, 333]
    assert 444 not in guilds_used
    # A global sync would be sync() with no guild kwarg at all.
    assert all("guild" in call.kwargs for call in bot.tree.sync.await_args_list)


# --- command copying ----------------------------------------------------


async def test_global_commands_are_copied_into_each_guild_before_syncing(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    seen: dict[int, set[str]] = {}

    async def _fake_sync(*, guild: discord.abc.Snowflake | None = None) -> list:
        # By the time sync runs, the guild must already hold the full command set.
        seen[guild.id] = {command.name for command in bot.tree.get_commands(guild=guild)}  # type: ignore[union-attr]
        return []

    bot.tree.sync = AsyncMock(side_effect=_fake_sync)  # type: ignore[method-assign]
    _set_guilds(bot, 111, 222)

    await bot.on_ready()

    assert seen[111] >= EXPECTED_COMMANDS
    assert seen[222] >= EXPECTED_COMMANDS


async def test_copying_commands_to_a_guild_leaves_the_global_set_intact(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    before = {command.name for command in bot.tree.get_commands()}
    _set_guilds(bot, 111)

    await bot.on_ready()

    assert {command.name for command in bot.tree.get_commands()} == before


# --- failure handling ---------------------------------------------------


async def test_a_failing_guild_does_not_block_the_others(
    bot: GuildDeskBot, caplog: pytest.LogCaptureFixture
) -> None:
    await bot.setup_hook()

    async def _flaky_sync(*, guild: discord.abc.Snowflake | None = None) -> list:
        if guild.id == 222:  # type: ignore[union-attr]
            raise _http_error()
        return []

    bot.tree.sync = AsyncMock(side_effect=_flaky_sync)  # type: ignore[method-assign]
    _set_guilds(bot, 111, 222, 333)

    with caplog.at_level(logging.INFO, logger="discord_bot.client"):
        await bot.on_ready()  # must not raise

    assert sorted(_synced_guild_ids(bot)) == [111, 222, 333]
    failures = [
        record for record in caplog.records if record.getMessage() == "guild_command_sync_failed"
    ]
    assert len(failures) == 1
    assert failures[0].guild_id == 222  # type: ignore[attr-defined]
    assert failures[0].status == 403  # type: ignore[attr-defined]
    assert failures[0].code == 50001  # type: ignore[attr-defined]


async def test_failed_guild_is_retried_but_successes_are_not(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    attempts: dict[int, int] = {}

    async def _sync(*, guild: discord.abc.Snowflake | None = None) -> list:
        gid = guild.id  # type: ignore[union-attr]
        attempts[gid] = attempts.get(gid, 0) + 1
        if gid == 222 and attempts[gid] == 1:
            raise _http_error()
        return []

    bot.tree.sync = AsyncMock(side_effect=_sync)  # type: ignore[method-assign]
    _set_guilds(bot, 111, 222)

    await bot.on_ready()
    await bot.on_ready()

    assert attempts == {111: 1, 222: 2}


async def test_unexpected_errors_are_contained_and_logged(
    bot: GuildDeskBot, caplog: pytest.LogCaptureFixture
) -> None:
    await bot.setup_hook()
    bot.tree.sync = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    _set_guilds(bot, 111)

    with caplog.at_level(logging.ERROR, logger="discord_bot.client"):
        await bot.on_ready()  # must not raise

    assert any(record.getMessage() == "guild_command_sync_error" for record in caplog.records)


async def test_sync_logs_never_contain_the_bot_token(
    bot: GuildDeskBot, caplog: pytest.LogCaptureFixture
) -> None:
    await bot.setup_hook()
    bot.tree.sync = AsyncMock(side_effect=_http_error())  # type: ignore[method-assign]
    _set_guilds(bot, 111)

    with caplog.at_level(logging.DEBUG, logger="discord_bot.client"):
        await bot.on_ready()

    assert "test-token-not-real" not in caplog.text


# --- duplicate / unnecessary calls --------------------------------------


async def test_repeated_on_ready_events_do_not_resync(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111, 222)

    await bot.on_ready()
    await bot.on_ready()
    await bot.on_ready()

    assert sorted(_synced_guild_ids(bot)) == [111, 222]


async def test_guild_join_for_an_already_synced_guild_is_a_no_op(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111)
    await bot.on_ready()
    bot.tree.sync.reset_mock()

    await bot.on_guild_join(_guild(111))  # type: ignore[arg-type]

    bot.tree.sync.assert_not_awaited()


async def test_concurrent_ready_and_join_sync_a_guild_only_once(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    gate = asyncio.Event()

    async def _slow_sync(*, guild: discord.abc.Snowflake | None = None) -> list:
        await gate.wait()
        return []

    bot.tree.sync = AsyncMock(side_effect=_slow_sync)  # type: ignore[method-assign]
    _set_guilds(bot, 111)

    ready = asyncio.create_task(bot.on_ready())
    join = asyncio.create_task(bot.on_guild_join(_guild(111)))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(ready, join)

    assert _synced_guild_ids(bot) == [111]


async def test_a_guild_that_was_removed_and_reinvited_is_synced_again(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111)
    await bot.on_ready()

    await bot.on_guild_remove(_guild(111))  # type: ignore[arg-type]
    await bot.on_guild_join(_guild(111))  # type: ignore[arg-type]

    assert _synced_guild_ids(bot) == [111, 111]


async def test_removing_one_guild_does_not_affect_other_guilds_state(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    _set_guilds(bot, 111, 222)
    await bot.on_ready()
    bot.tree.sync.reset_mock()

    await bot.on_guild_remove(_guild(111))  # type: ignore[arg-type]
    await bot.on_ready()  # 222 stays synced, 111 is still in the (mocked) guild list

    assert _synced_guild_ids(bot) == [111]


# --- existing behaviour preserved ---------------------------------------


async def test_setup_hook_still_registers_every_enabled_command_and_the_persistent_view(
    bot: GuildDeskBot,
) -> None:
    await bot.setup_hook()

    names = {command.name for command in bot.tree.get_commands()}
    assert names >= EXPECTED_COMMANDS
    assert {"ticket-panel-post"} <= names
    assert any(view.__class__.__name__ == "TicketControlView" for view in bot.persistent_views)


async def test_guilddesk_status_keeps_its_server_only_guard(bot: GuildDeskBot) -> None:
    await bot.setup_hook()

    status = bot.tree.get_command("guilddesk-status")
    assert status is not None

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = None
    interaction.response = AsyncMock()
    cog = bot.get_cog("SetupCog")
    await status.callback(cog, interaction)  # type: ignore[attr-defined]

    interaction.response.send_message.assert_awaited_once()


# --- stale global commands (review finding C5) --------------------------------
#
# The previous release synced the command set GLOBALLY whenever DISCORD_GUILD_ID was unset
# or 0 (the default), so production has global copies of our commands. Per-guild sync adds
# guild copies, and Discord lists a global and a guild command with the same name twice.


def _remote(name: str, kind: discord.AppCommandType = discord.AppCommandType.chat_input):
    command = MagicMock(spec=discord.app_commands.AppCommand)
    command.name = name
    command.type = kind
    command.delete = AsyncMock()
    return command


def _deleted(commands) -> set[str]:
    return {c.name for c in commands if c.delete.await_count}


async def test_stale_global_copies_of_our_commands_are_removed_after_guild_sync(
    bot: GuildDeskBot,
) -> None:
    await bot.setup_hook()
    ours = [_remote(name) for name in sorted(EXPECTED_COMMANDS)]
    unrelated = [
        _remote("some-other-tool"),  # not one of ours
        _remote("ping", discord.AppCommandType.user),  # our name, different command type
    ]
    order: list[str] = []
    bot.tree.sync = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda **kw: order.append("guild-sync") or []
    )
    bot.tree.fetch_commands = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda **kw: order.append("fetch-global") or ours + unrelated
    )
    _set_guilds(bot, 111, 222)

    await bot.on_ready()

    assert _deleted(ours) == EXPECTED_COMMANDS
    assert _deleted(unrelated) == set()
    assert order == ["guild-sync", "guild-sync", "fetch-global"]  # guilds first
    # Only the GLOBAL scope is listed and cleaned; guild commands are never touched by it...
    assert all(
        c.kwargs.get("guild") is None for c in bot.tree.fetch_commands.await_args_list
    )
    # ...and no bulk overwrite of the global scope ever happens (it would delete everything).
    assert all(c.kwargs.get("guild") is not None for c in bot.tree.sync.await_args_list)


async def test_cleanup_waits_until_every_guild_has_its_own_copy(bot: GuildDeskBot) -> None:
    """If a guild's sync failed, deleting the global command would leave that guild with no
    command at all, so the cleanup waits for a later on_ready where every guild succeeded."""
    await bot.setup_hook()
    ours = [_remote(name) for name in sorted(EXPECTED_COMMANDS)]
    bot.tree.fetch_commands = AsyncMock(return_value=ours)  # type: ignore[method-assign]
    attempts: dict[int, int] = {}

    async def _sync(*, guild=None):
        attempts[guild.id] = attempts.get(guild.id, 0) + 1
        if guild.id == 222 and attempts[guild.id] == 1:
            raise _http_error()
        return []

    bot.tree.sync = AsyncMock(side_effect=_sync)  # type: ignore[method-assign]
    _set_guilds(bot, 111, 222)

    await bot.on_ready()
    bot.tree.fetch_commands.assert_not_awaited()
    assert _deleted(ours) == set()

    await bot.on_ready()  # 222 succeeds now
    assert _deleted(ours) == EXPECTED_COMMANDS


async def test_cleanup_runs_once_and_retries_after_a_failure(
    bot: GuildDeskBot, caplog: pytest.LogCaptureFixture
) -> None:
    await bot.setup_hook()
    first, second = _remote("ping"), _remote("guilddesk-setup")
    first.delete = AsyncMock(side_effect=[_http_error(500, 0, "boom"), None])
    bot.tree.fetch_commands = AsyncMock(return_value=[first, second])  # type: ignore[method-assign]
    _set_guilds(bot, 111)

    with caplog.at_level(logging.WARNING, logger="discord_bot.client"):
        await bot.on_ready()  # must not raise
    assert any(r.getMessage() == "stale_global_command_cleanup_failed" for r in caplog.records)

    await bot.on_ready()  # retried
    await bot.on_ready()  # done: not fetched again
    assert first.delete.await_count == 2
    assert bot.tree.fetch_commands.await_count == 2


async def test_a_command_already_gone_counts_as_removed(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    gone = _remote("ping")
    response = MagicMock(status=404, reason="Not Found")
    gone.delete = AsyncMock(
        side_effect=discord.NotFound(response, {"code": 10063, "message": "Unknown"})
    )
    bot.tree.fetch_commands = AsyncMock(return_value=[gone])  # type: ignore[method-assign]
    _set_guilds(bot, 111)

    await bot.on_ready()
    await bot.on_ready()

    assert bot.tree.fetch_commands.await_count == 1


async def test_cleanup_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    bot = GuildDeskBot(_settings(discord_cleanup_stale_global_commands=False))
    bot.tree.sync = AsyncMock(return_value=[])  # type: ignore[method-assign]
    bot.tree.fetch_commands = AsyncMock(return_value=[_remote("ping")])  # type: ignore[method-assign]
    monkeypatch.setattr(GuildDeskBot, "guilds", property(lambda self: [_guild(111)]), raising=False)
    try:
        await bot.setup_hook()
        await bot.on_ready()
    finally:
        await bot.api_client.aclose()
    bot.tree.fetch_commands.assert_not_awaited()


async def test_joining_a_guild_does_not_trigger_the_global_cleanup(bot: GuildDeskBot) -> None:
    await bot.setup_hook()
    await bot.on_guild_join(_guild(333))  # type: ignore[arg-type]
    bot.tree.fetch_commands.assert_not_awaited()


async def test_a_configured_guild_id_is_reported_as_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="discord_bot.client"):
        bot = GuildDeskBot(_settings(discord_guild_id=111))
    await bot.api_client.aclose()
    assert any(r.getMessage() == "discord_guild_id_is_ignored" for r in caplog.records)
