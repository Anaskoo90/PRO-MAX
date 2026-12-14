"""/on-now — who from the team is on shift right now (from GuildDesk's schedule).

Only staff see it: members holding a staff role of any ticket category, or who can
Manage Server (the same Discord-side check the ticket buttons use). The answer is
ephemeral and holds names and shift times only."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from discord_bot.utils.permissions import has_staff_role_permission

if TYPE_CHECKING:
    from discord_bot.client import GuildDeskBot

_MAX_LINES = 25


class StaffCog(commands.Cog):
    def __init__(self, bot: "GuildDeskBot") -> None:
        self.bot = bot

    async def _staff_role_ids(self, guild_id: str) -> list[str] | None:
        result = await self.bot.api_client.list_ticket_categories(discord_guild_id=guild_id)
        if not result.ok:
            return None
        return sorted({role for c in result.categories for role in c.staff_discord_role_ids})

    @app_commands.command(name="on-now", description="Who from the team is on shift right now")
    @app_commands.describe(timezone="Optional. Shifts are shown in the time zone they were set in.")
    async def on_now(self, interaction: discord.Interaction, timezone: str = "UTC") -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        guild_id = str(interaction.guild.id)
        staff_roles = await self._staff_role_ids(guild_id)
        if not has_staff_role_permission(interaction, staff_roles or []):
            await interaction.response.send_message("Only the team can see who is on now.", ephemeral=True)
            return
        result = await self.bot.api_client.staff_on_now(discord_guild_id=guild_id, tz=timezone.strip() or "UTC")
        if not result.ok:
            await interaction.response.send_message(f"Couldn't check: {result.error_message}", ephemeral=True)
            return
        if not result.entries:
            await interaction.response.send_message("Nobody is on shift right now.", ephemeral=True)
            return
        lines = [
            f"• {discord.utils.escape_markdown(e.display_name)} — {e.start_time}–{e.end_time} ({e.timezone})"
            for e in result.entries[:_MAX_LINES]
        ]
        if len(result.entries) > _MAX_LINES:
            lines.append(f"…and {len(result.entries) - _MAX_LINES} more")
        await interaction.response.send_message(
            "On shift now:\n" + "\n".join(lines),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: "GuildDeskBot") -> None:
    await bot.add_cog(StaffCog(bot))
