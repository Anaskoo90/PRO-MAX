"""Archiving Discord ticket-channel messages and attachments into GuildDesk, reliably.

One code path serves live messages (on_message) and recovery (backfill):

- Transient failures (API unreachable, 5xx, 429) are retried with exponential backoff. A
  permanent refusal (4xx: not a ticket channel, closed ticket, conflicting data) is not retried.
- Anything still missing is recovered by backfill: on start, after a reconnect, and every few
  minutes, each open ticket channel is re-read from a look-back window before the newest message
  the archive already holds (the API's checkpoint). The API also lists the Discord message and
  attachment IDs it already holds, so only real gaps are replayed: a message that failed while a
  later one succeeded, or an attachment whose message text was saved. Replays are safe anyway,
  because the API stores each Discord message and attachment ID at most once.
- Replayed messages carry Discord's own send time, so the web transcript keeps its order.

Nothing here logs message text, attachment contents or secrets: only IDs and outcomes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import discord

_logger = logging.getLogger("discord_bot.services.ticket_sync")

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
DEFAULT_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0, 2.0)
BACKFILL_HISTORY_LIMIT = 1000
# How far before the checkpoint backfill looks for gaps. Live retries and a pass every few minutes
# leave gaps only minutes old, so six hours is generous while keeping each pass small.
BACKFILL_LOOKBACK_MS = 6 * 60 * 60 * 1000
_DISCORD_EPOCH_MS = 1420070400000
_MAX_REMEMBERED_REFUSALS = 10000


def _lookback_start(checkpoint_id: str | None) -> discord.Object | None:
    """The snowflake BACKFILL_LOOKBACK_MS before the checkpoint message (None: read from the start)."""
    if not checkpoint_id:
        return None
    sent_ms = (int(checkpoint_id) >> 22) + _DISCORD_EPOCH_MS
    start_ms = sent_ms - BACKFILL_LOOKBACK_MS - _DISCORD_EPOCH_MS
    if start_ms <= 0:
        return None
    return discord.Object(id=start_ms << 22)


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    """`complete`: everything in the message is archived (or was refused for good)."""

    is_ticket_channel: bool
    complete: bool


def _is_transient(result: Any) -> bool:
    return bool(getattr(result, "retryable", False))


async def _with_retry(
    call: Callable[[], Awaitable[Any]], *, delays: Sequence[float], sleep: Callable[[float], Awaitable[None]]
) -> Any:
    result = await call()
    for delay in delays:
        if result.ok or not _is_transient(result):
            return result
        await sleep(delay)
        result = await call()
    return result


class TicketMessageSync:
    def __init__(
        self,
        api_client: Any,
        *,
        retry_delays: Sequence[float] = DEFAULT_RETRY_DELAYS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api = api_client
        self._delays = tuple(retry_delays)
        self._sleep = sleep
        self._backfill_lock = asyncio.Lock()
        # Attachments the API refused for good (type or size): backfill does not download them again.
        self._refused_attachment_ids: set[str] = set()

    async def sync_message(
        self,
        message: discord.Message,
        *,
        replay: bool = False,
        text_archived: bool = False,
        archived_attachment_ids: frozenset[str] = frozenset(),
    ) -> SyncOutcome:
        if message.guild is None or message.author.bot:
            return SyncOutcome(is_ticket_channel=False, complete=True)
        channel_id = str(message.channel.id)
        sent_at = message.created_at if replay else None
        complete = True
        is_ticket_channel = False

        if message.content.strip() and not text_archived:
            result = await _with_retry(
                lambda: self._api.add_ticket_message_by_channel(
                    discord_channel_id=channel_id,
                    body=message.content,
                    author_discord_user_id=str(message.author.id),
                    discord_message_id=str(message.id),
                    sent_at=sent_at,
                ),
                delays=self._delays,
                sleep=self._sleep,
            )
            if result.not_a_ticket_channel:
                return SyncOutcome(is_ticket_channel=False, complete=True)
            if not result.ok:
                complete = complete and not _is_transient(result)
                _logger.warning(
                    "ticket_message_archive_failed",
                    extra={
                        "discord_channel_id": channel_id,
                        "discord_message_id": str(message.id),
                        "retryable": _is_transient(result),
                    },
                )
                if not _is_transient(result):
                    return SyncOutcome(is_ticket_channel=True, complete=True)
            is_ticket_channel = True

        pending = [
            a
            for a in message.attachments
            if str(a.id) not in archived_attachment_ids and str(a.id) not in self._refused_attachment_ids
        ]
        if not pending:
            return SyncOutcome(is_ticket_channel=is_ticket_channel or text_archived, complete=complete)

        if not is_ticket_channel and not text_archived:
            ticket = await _with_retry(
                lambda: self._api.get_ticket_by_channel(discord_channel_id=channel_id),
                delays=self._delays,
                sleep=self._sleep,
            )
            if not ticket.ok:
                transient = _is_transient(ticket)
                return SyncOutcome(is_ticket_channel=False, complete=not transient)
            is_ticket_channel = True

        is_ticket_channel = True
        for attachment in pending:
            if attachment.size <= 0 or attachment.size > MAX_ATTACHMENT_BYTES:
                _logger.warning("ticket_attachment_size_rejected", extra={"discord_attachment_id": str(attachment.id)})
                continue
            try:
                content = await attachment.read()
            except discord.HTTPException:
                complete = False
                _logger.warning(
                    "ticket_attachment_download_failed", extra={"discord_attachment_id": str(attachment.id)}
                )
                continue
            result = await _with_retry(
                lambda attachment=attachment, content=content: self._api.upload_ticket_attachment_by_channel(
                    discord_channel_id=channel_id,
                    filename=attachment.filename,
                    content_type=attachment.content_type or "application/octet-stream",
                    content=content,
                    uploaded_by_discord_user_id=str(message.author.id),
                    discord_attachment_id=str(attachment.id),
                ),
                delays=self._delays,
                sleep=self._sleep,
            )
            if not result.ok and not result.not_a_ticket_channel:
                complete = complete and not _is_transient(result)
                if not _is_transient(result) and len(self._refused_attachment_ids) < _MAX_REMEMBERED_REFUSALS:
                    self._refused_attachment_ids.add(str(attachment.id))
                _logger.warning(
                    "ticket_attachment_archive_failed",
                    extra={"discord_attachment_id": str(attachment.id), "retryable": _is_transient(result)},
                )
        return SyncOutcome(is_ticket_channel=is_ticket_channel, complete=complete)

    async def backfill_guild(self, guild: discord.Guild) -> int:
        """Re-reads every open ticket channel of `guild` after its checkpoint. Returns the number of
        messages replayed. Safe to run at any time and concurrently with live traffic."""
        state = await self._api.list_active_tickets_for_sync(discord_guild_id=str(guild.id))
        if not state.ok:
            _logger.warning("ticket_backfill_checkpoint_failed", extra={"discord_guild_id": str(guild.id)})
            return 0
        replayed = 0
        for ticket in state.tickets:
            channel = guild.get_channel(int(ticket.discord_channel_id))
            if channel is None or not hasattr(channel, "history"):
                continue
            after = _lookback_start(ticket.last_discord_message_id)
            archived_messages = ticket.archived_discord_message_ids
            archived_attachments = ticket.archived_discord_attachment_ids
            try:
                async for message in channel.history(limit=BACKFILL_HISTORY_LIMIT, after=after, oldest_first=True):
                    if message.author.bot:
                        continue
                    text_archived = str(message.id) in archived_messages or not message.content.strip()
                    attachments_done = all(
                        str(a.id) in archived_attachments or str(a.id) in self._refused_attachment_ids
                        for a in message.attachments
                    )
                    if text_archived and attachments_done:
                        continue
                    await self.sync_message(
                        message,
                        replay=True,
                        text_archived=str(message.id) in archived_messages,
                        archived_attachment_ids=archived_attachments,
                    )
                    replayed += 1
            except discord.HTTPException:
                _logger.warning(
                    "ticket_backfill_channel_failed", extra={"discord_channel_id": ticket.discord_channel_id}
                )
        if replayed:
            _logger.info("ticket_backfill_replayed", extra={"discord_guild_id": str(guild.id), "count": replayed})
        return replayed

    async def backfill_all(self, guilds: Sequence[discord.Guild]) -> int:
        if self._backfill_lock.locked():
            return 0  # a pass is already running; the next one picks up anything new
        async with self._backfill_lock:
            total = 0
            for guild in guilds:
                total += await self.backfill_guild(guild)
            return total
