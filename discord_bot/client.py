"""
The bot's Client subclass — owns the shared ApiClient instance and the
cog/command-tree lifecycle. Slash-command-only: `command_prefix` is set to
`commands.when_mentioned` purely because `commands.Bot` requires one; no
text-prefix commands are defined anywhere in this project.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

import discord
from discord.ext import commands

from discord_bot.config import DiscordBotSettings
from discord_bot.services.api_client import ApiClient
from discord_bot.services.name_reporter import NameReporter
from discord_bot.services.reply_delivery import ReplyDeliverer
from discord_bot.services.ticket_sync import TicketMessageSync
from discord_bot.views.ticket_views import PANEL_DYNAMIC_ITEMS, TicketControlView

_logger = logging.getLogger("discord_bot.client")

# One cog per line, loaded in setup_hook — orders/wallet exist only as
# architectural placeholders for now (see their module docstrings) and are
# deliberately left out of this list until they're actually implemented.
# Backfill pass interval: the longest a missed message stays out of the web transcript
# while the bot and API are both up.
BACKFILL_INTERVAL_SECONDS = 300
# How often the bot asks for replies written on the website (the most a reply waits to appear).
REPLY_DELIVERY_INTERVAL_SECONDS = 3

_ENABLED_EXTENSIONS: tuple[str, ...] = (
    "discord_bot.cogs.ping",
    "discord_bot.cogs.setup",
    "discord_bot.cogs.tickets",
    "discord_bot.cogs.staff",
)


class GuildDeskBot(commands.Bot):
    def __init__(self, settings: DiscordBotSettings) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            application_id=settings.discord_application_id,
        )
        self._settings = settings
        self.api_client = ApiClient(
            base_url=settings.api_url, bot_service_secret=settings.service_secret
        )
        # Guilds whose command set is already synced in this process. Guarded
        # by a lock so on_ready (which Discord may fire again on every
        # reconnect) and on_guild_join can never sync the same guild twice.
        self.name_reporter = NameReporter(self.api_client)
        self.ticket_sync = TicketMessageSync(self.api_client, name_reporter=self.name_reporter)
        self._backfill_task: asyncio.Task | None = None
        self.reply_deliverer = ReplyDeliverer(
            self.api_client, on_channel_restored=lambda channel_id: self.ticket_sync.forget_closed_notice(channel_id)
        )
        self._reply_task: asyncio.Task | None = None
        # asyncio keeps only weak references to tasks: hold one-off passes until they finish.
        self._one_off_tasks: set[asyncio.Task] = set()
        self._synced_guild_ids: set[int] = set()
        self._guild_sync_lock = asyncio.Lock()
        self._stale_global_commands_removed = False
        if settings.discord_guild_id:
            _logger.warning(
                "discord_guild_id_is_ignored",
                extra={"discord_guild_id": settings.discord_guild_id},
            )

    async def setup_hook(self) -> None:
        for extension in _ENABLED_EXTENSIONS:
            await self.load_extension(extension)

        # Persistent view: re-registers TicketControlView's fixed custom_ids
        # (ticket_control:claim/unclaim/transfer/close) so buttons on
        # already-sent messages keep working after a bot restart — every
        # callback resolves its ticket via the channel it fired in, so one
        # shared instance serves every ticket channel (see
        # views/ticket_views.py's module docstring).
        self.add_view(TicketControlView(bot=self))
        # The ticket panel's buttons and menu: rebuilt from their custom_ids, so panels posted
        # before a restart keep working.
        self.add_dynamic_items(*PANEL_DYNAMIC_ITEMS)

        # Commands are deliberately NOT synced here: the guild list is not
        # known yet in setup_hook. Per-guild sync happens in on_ready (every
        # guild the bot is already in) and on_guild_join (newly invited
        # guilds) — see _sync_guild_commands. No global sync is performed.

    async def _sync_guild_commands(self, guild: discord.abc.Snowflake) -> bool:
        """Copy the global command set to `guild` and sync it there.

        Returns True when a sync was performed, False when it was skipped
        (already synced in this process) or failed. Never raises for Discord
        API errors: one guild failing (e.g. the bot was invited without the
        `applications.commands` scope) must not block the others.
        """
        async with self._guild_sync_lock:
            if guild.id in self._synced_guild_ids:
                _logger.debug("guild_commands_already_synced", extra={"guild_id": guild.id})
                return False
            try:
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
            except discord.HTTPException as exc:
                # Not marked as synced, so the next on_ready/join retries it.
                _logger.warning(
                    "guild_command_sync_failed",
                    extra={"guild_id": guild.id, "status": exc.status, "code": exc.code},
                )
                return False
            except Exception:
                _logger.exception("guild_command_sync_error", extra={"guild_id": guild.id})
                return False
            self._synced_guild_ids.add(guild.id)
            _logger.info(
                "synced_guild_commands", extra={"guild_id": guild.id, "count": len(synced)}
            )
            return True

    async def _remove_stale_global_commands(self) -> None:
        """Delete GLOBAL registrations of this bot's own commands (review finding C5).

        Earlier releases synced globally whenever DISCORD_GUILD_ID was unset or 0 (the
        default), so those global commands still exist and Discord shows them next to the
        per-guild copies: every command appears twice. Safety rules:
        - only the global scope is listed; guild commands are never touched here;
        - only commands whose (name, type) match one this bot defines are deleted, one by
          one - never a bulk overwrite of the global scope, which would also remove any
          command this code does not know about;
        - the caller runs it only once every guild the bot is in holds its own copy, so no
          guild is ever left without a command;
        - a failure is logged and retried on the next on_ready; once done, not repeated.
        """
        if self._stale_global_commands_removed:
            return
        if not self._settings.discord_cleanup_stale_global_commands:
            return
        ours = {
            (command.name, getattr(command, "type", discord.AppCommandType.chat_input))
            for command in self.tree.get_commands()
        }
        removed = kept = 0
        try:
            for command in await self.tree.fetch_commands():
                if (command.name, command.type) not in ours:
                    kept += 1
                    continue
                with contextlib.suppress(discord.NotFound):  # already gone counts as removed
                    await command.delete()
                removed += 1
        except discord.HTTPException as exc:
            _logger.warning(
                "stale_global_command_cleanup_failed",
                extra={"status": exc.status, "code": exc.code, "removed": removed},
            )
            return
        except Exception:
            _logger.exception("stale_global_command_cleanup_error", extra={"removed": removed})
            return
        self._stale_global_commands_removed = True
        _logger.info(
            "stale_global_commands_removed", extra={"removed": removed, "kept_unrelated": kept}
        )

    async def on_ready(self) -> None:
        # May fire again after a reconnect; already-synced guilds are skipped.
        guilds = list(self.guilds)
        for guild in guilds:
            await self._sync_guild_commands(guild)
        if all(guild.id in self._synced_guild_ids for guild in guilds):
            await self._remove_stale_global_commands()
        self._start_backfill()
        if self._reply_task is None or self._reply_task.done():
            self._reply_task = asyncio.create_task(self._reply_delivery_loop())

    async def on_resumed(self) -> None:
        # Messages sent while the gateway was down are recovered from channel history.
        self._start_backfill(immediate_only=True)

    def _start_backfill(self, *, immediate_only: bool = False) -> None:
        if immediate_only:
            task = asyncio.create_task(self._backfill_once())
            self._one_off_tasks.add(task)
            task.add_done_callback(self._one_off_tasks.discard)
            return
        if self._backfill_task is None or self._backfill_task.done():
            self._backfill_task = asyncio.create_task(self._backfill_loop())

    async def _backfill_once(self) -> None:
        try:
            await self.ticket_sync.backfill_all(list(self.guilds))
        except Exception:  # never let a backfill pass take the bot down
            _logger.exception("ticket_backfill_pass_failed")

    async def _backfill_loop(self) -> None:
        while not self.is_closed():
            await self._backfill_once()
            await asyncio.sleep(BACKFILL_INTERVAL_SECONDS)

    async def _reply_delivery_loop(self) -> None:
        while not self.is_closed():
            try:
                await self.reply_deliverer.deliver_once(self, list(self.guilds))
            except Exception:  # never let one pass stop replies from the website
                _logger.exception("reply_delivery_pass_failed")
            await asyncio.sleep(REPLY_DELIVERY_INTERVAL_SECONDS)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self._sync_guild_commands(guild)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        # Discord drops a guild's commands when the bot leaves, so a later
        # re-invite must be synced again.
        self._synced_guild_ids.discard(guild.id)

    async def close(self) -> None:
        for task in list(self._one_off_tasks):
            task.cancel()
        if self._reply_task is not None:
            self._reply_task.cancel()
        if self._backfill_task is not None:
            self._backfill_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._backfill_task
        await self.api_client.aclose()
        await super().close()
