from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord

from discord_bot.cogs.staff import StaffCog
from discord_bot.services.api_client import (
    OnNowEntry,
    OnNowResult,
    TicketCategoriesResult,
    TicketCategoryData,
)


def _bot(*, entries=None, ok=True, error=None, staff_roles=("700",)) -> MagicMock:
    bot = MagicMock()
    bot.api_client = MagicMock()
    bot.api_client.list_ticket_categories = AsyncMock(return_value=TicketCategoriesResult(
        ok=True, categories=[TicketCategoryData(id="c", name="Billing", discord_category_channel_id="1",
                                                staff_discord_role_ids=list(staff_roles))]))
    bot.api_client.staff_on_now = AsyncMock(return_value=OnNowResult(ok=ok, entries=entries or [], error_message=error))
    return bot


def _interaction(*, role_ids=(), manage_guild=False, in_guild=True) -> discord.Interaction:
    interaction = MagicMock(spec=discord.Interaction)
    if in_guild:
        interaction.guild = MagicMock(spec=discord.Guild)
        interaction.guild.id = 111
    else:
        interaction.guild = None
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.guild_permissions = MagicMock(manage_guild=manage_guild)
    roles = []
    for rid in role_ids:
        role = MagicMock(spec=discord.Role)
        role.id = int(rid)
        roles.append(role)
    interaction.user.roles = roles
    interaction.response = AsyncMock()
    return interaction


def _reply(interaction) -> tuple[str, dict]:
    interaction.response.send_message.assert_awaited_once()
    args, kwargs = interaction.response.send_message.call_args
    return args[0], kwargs


async def test_staff_see_who_is_on_now_privately_and_without_pings() -> None:
    bot = _bot(entries=[OnNowEntry("Mo *Mate*", "09:00", "17:00", "Africa/Cairo"), OnNowEntry("Olivia", "08:00", "12:00")])
    cog = StaffCog(bot)
    interaction = _interaction(role_ids=("700",))

    await cog.on_now.callback(cog, interaction, "Africa/Cairo")

    bot.api_client.staff_on_now.assert_awaited_once_with(discord_guild_id="111", tz="Africa/Cairo")
    text, kwargs = _reply(interaction)
    # each shift is shown on its own clock
    assert "09:00–17:00 (Africa/Cairo)" in text and "08:00–12:00 (UTC)" in text and "Olivia" in text
    assert "Mo \\*Mate\\*" in text  # markdown in names is escaped
    assert kwargs["ephemeral"] is True
    assert kwargs["allowed_mentions"].everyone is False and kwargs["allowed_mentions"].users is False


async def test_server_managers_count_as_staff() -> None:
    bot = _bot(entries=[OnNowEntry("Mo", "09:00", "17:00")], staff_roles=())
    cog = StaffCog(bot)
    interaction = _interaction(manage_guild=True)
    await cog.on_now.callback(cog, interaction, "UTC")
    assert "Mo" in _reply(interaction)[0]


async def test_non_staff_are_refused_and_nothing_is_fetched() -> None:
    bot = _bot()
    cog = StaffCog(bot)
    interaction = _interaction(role_ids=("999",))
    await cog.on_now.callback(cog, interaction, "UTC")
    text, kwargs = _reply(interaction)
    assert "Only the team" in text and kwargs["ephemeral"] is True
    bot.api_client.staff_on_now.assert_not_awaited()


async def test_direct_messages_are_refused() -> None:
    bot = _bot()
    cog = StaffCog(bot)
    interaction = _interaction(in_guild=False)
    await cog.on_now.callback(cog, interaction, "UTC")
    assert "in a server" in _reply(interaction)[0]
    bot.api_client.staff_on_now.assert_not_awaited()


async def test_nobody_on_and_api_errors_are_explained() -> None:
    cog = StaffCog(_bot(entries=[]))
    interaction = _interaction(role_ids=("700",))
    await cog.on_now.callback(cog, interaction, "UTC")
    assert "Nobody is on shift" in _reply(interaction)[0]

    cog = StaffCog(_bot(ok=False, error="Unknown time zone"))
    interaction = _interaction(role_ids=("700",))
    await cog.on_now.callback(cog, interaction, "Mars/Base")
    assert "Unknown time zone" in _reply(interaction)[0]


async def test_long_lists_are_trimmed() -> None:
    entries = [OnNowEntry(f"P{i}", "00:00", "23:59") for i in range(30)]
    cog = StaffCog(_bot(entries=entries))
    interaction = _interaction(role_ids=("700",))
    await cog.on_now.callback(cog, interaction, "UTC")
    text = _reply(interaction)[0]
    assert "P24" in text and "P25" not in text and "and 5 more" in text

