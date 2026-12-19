"""Posts replies written on the GuildDesk website in their tickets' Discord channels.

The bot asks the API every few seconds for the replies waiting in the servers it is in. Each
reply comes leased to this bot for a minute: it is posted, then confirmed with the Discord
message ID so the website shows it as sent. If the API can't be reached for the confirmation,
the lease runs out and the reply is handed out again. Replies whose channel is gone or that the
bot can't post in are reported as failed straight away, so staff see it and can send them again.

The bot's own messages are never archived back into the ticket (ticket_sync skips bot authors),
so a delivered reply appears once in the transcript: as the staff member's message.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

import discord

from discord_bot.services.api_client import ApiClient, ReplyDelivery
from discord_bot.services.ticket_channels import looks_closed, restore_reopened_channel

_logger = logging.getLogger("discord_bot.reply_delivery")

DISCORD_MESSAGE_LIMIT = 2000


def format_reply(delivery: ReplyDelivery) -> list[str]:
    """The Discord message(s) for a reply: the writer's name on top, the text split to fit."""
    header = f"**{discord.utils.escape_markdown(delivery.author_name)}** · GuildDesk\n"
    room = DISCORD_MESSAGE_LIMIT - len(header)
    body = delivery.body
    parts = [body[i : i + room] for i in range(0, len(body), room)] or [""]
    return [header + parts[0], *parts[1:]]


class ReplyDeliverer:
    def __init__(self, api: ApiClient, *, on_channel_restored: Callable[[int], None] | None = None) -> None:
        self._api = api
        self._on_channel_restored = on_channel_restored

    async def deliver_once(self, client: discord.Client, guilds: Sequence[discord.Guild]) -> int:
        """One pass: post every waiting reply. Returns how many were posted and confirmed."""
        if not guilds:
            return 0
        result = await self._api.claim_reply_deliveries(discord_guild_ids=[str(g.id) for g in guilds])
        if not result.ok:
            return 0
        delivered = 0
        for delivery in result.deliveries:
            if await self._deliver(client, delivery):
                delivered += 1
        return delivered

    async def _deliver(self, client: discord.Client, delivery: ReplyDelivery) -> bool:
        try:
            channel = client.get_channel(int(delivery.discord_channel_id)) or await client.fetch_channel(
                int(delivery.discord_channel_id)
            )
        except (discord.NotFound, discord.Forbidden):
            await self._api.report_reply_delivery_failure(message_id=delivery.message_id)
            _logger.warning("reply_channel_unavailable", extra={"message_id": delivery.message_id})
            return False
        except discord.HTTPException:
            return False  # transient: the lease runs out and the reply comes back
        if not isinstance(channel, discord.abc.Messageable):
            await self._api.report_reply_delivery_failure(message_id=delivery.message_id)
            return False
        # Replies are only handed out for tickets that aren't closed, so a closed-looking channel
        # means the ticket was reopened on the website: put the channel back first.
        if isinstance(channel, discord.TextChannel) and looks_closed(channel):
            await restore_reopened_channel(channel)
            if self._on_channel_restored is not None:
                self._on_channel_restored(channel.id)
        first: discord.Message | None = None
        try:
            for part in format_reply(delivery):
                sent = await channel.send(part, allowed_mentions=discord.AllowedMentions.none())
                first = first or sent
        except discord.Forbidden:
            await self._api.report_reply_delivery_failure(message_id=delivery.message_id)
            _logger.warning("reply_send_forbidden", extra={"message_id": delivery.message_id})
            return False
        except discord.HTTPException:
            if first is None:
                return False  # nothing posted yet: try again after the lease
        if first is None:
            return False
        # Posted (at least its first part): confirm it, so it isn't posted twice.
        confirmed = await self._api.confirm_reply_delivery(
            message_id=delivery.message_id, discord_message_id=str(first.id)
        )
        if not confirmed:
            _logger.warning("reply_confirmation_failed", extra={"message_id": delivery.message_id})
        return confirmed
