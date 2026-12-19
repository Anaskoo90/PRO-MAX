"""What a ticket channel looks like when its ticket is closed, and putting it back on reopen.

On close the bot renames the channel closed-<name> (needs Manage Channels) and, if it also has
Manage Roles, makes the members in it read-only (views/ticket_views._mark_closed_channel). On
reopen it reverses both: the name loses the prefix and members can write and attach again, as
they could when the ticket was opened.
"""

from __future__ import annotations

import logging

import discord

CLOSED_PREFIX = "closed-"

_logger = logging.getLogger("discord_bot.ticket_channels")


def looks_closed(channel: object) -> bool:
    name = getattr(channel, "name", None)
    return isinstance(name, str) and name.startswith(CLOSED_PREFIX)


async def restore_reopened_channel(channel: discord.TextChannel) -> bool:
    """Undo the closed look of a reopened ticket's channel. Returns whether it is renamed back."""
    renamed = not looks_closed(channel)
    if not renamed:
        try:
            await channel.edit(name=channel.name[len(CLOSED_PREFIX):] or "ticket", reason="GuildDesk ticket reopened")
            renamed = True
        except discord.HTTPException:
            _logger.warning("ticket_channel_unrename_failed", exc_info=True)
    me = channel.guild.me
    if not channel.permissions_for(me).manage_roles:
        return renamed
    overwrites = dict(channel.overwrites)
    changed = False
    for target, overwrite in overwrites.items():
        if isinstance(target, discord.Member) and target != me and overwrite.send_messages is False:
            overwrite.update(send_messages=True, attach_files=True, add_reactions=None)
            changed = True
    if changed:
        try:
            await channel.edit(overwrites=overwrites, reason="GuildDesk ticket reopened")
        except discord.HTTPException:
            _logger.warning("ticket_channel_unlock_failed", exc_info=True)
    return renamed
