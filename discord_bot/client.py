"""
The bot's Client subclass — owns the shared ApiClient instance and the
cog/command-tree lifecycle. Slash-command-only: `command_prefix` is set to
`commands.when_mentioned` purely because `commands.Bot` requires one; no
text-prefix commands are defined anywhere in this project.
"""

from __future__ import annotations

import asyncio
import logging

import discord
from discord.ext import commands

from discord_bot.config import DiscordBotSettings
from discord_bot.services.api_client import ApiClient
from discord_bot.views.ticket_views import TicketControlView

_logger = logging.getLogger("discord_bot.client")

# One cog per line, loaded in setup_hook — orders/wallet exist only as
# architectural placeholders for now (see their module docstrings) and are
# deliberately left out of this list until they're actually implemented.
_ENABLED_EXTENSIONS: tuple[str, ...] = ("discord_bot.cogs.ping", "discord_bot.cogs.setup", "discord_bot.cogs.tickets")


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
        self.api_client = ApiClient(base_url=settings.api_url, bot_service_secret=settings.platform_service_secret)
        # Guilds whose command set is already synced in this process. Guarded
        # by a lock so on_ready (which Discord may fire again on every
        # reconnect) and on_guild_join can never sync the same guild twice.
        self._synced_guild_ids: set[int] = set()
        self._guild_sync_lock = asyncio.Lock()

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

    async def on_ready(self) -> None:
        # May fire again after a reconnect; already-synced guilds are skipped.
        for guild in list(self.guilds):
            await self._sync_guild_commands(guild)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self._sync_guild_commands(guild)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        # Discord drops a guild's commands when the bot leaves, so a later
        # re-invite must be synced again.
        self._synced_guild_ids.discard(guild.id)

    async def close(self) -> None:
        await self.api_client.aclose()
        await super().close()
