"""Archiving Discord ticket-channel messages and attachments into GuildDesk, reliably.

One code path serves live messages (on_message) and recovery (backfill):

- Transient failures (API unreachable, 5xx, 429) are retried with exponential backoff. A
  permanent refusal (4xx: not a ticket channel, closed ticket, conflicting data) is not retried.
- Anything still missing is recovered by backfill: on start, after a reconnect, and every few
  minutes, every open ticket channel (the API lists them page by page) is re-read from a
  look-back window before the newest message the archive already holds (the API's checkpoint)
  up to the present. For each page of 100 messages the bot asks the API which message and
  attachment IDs it already holds, so only real gaps are replayed (a message that failed while a
  later one succeeded, or an attachment whose message text was saved) and no request grows with
  the channel. Replays are safe anyway, because the API stores each Discord message and
  attachment ID at most once.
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

from discord_bot.services.name_reporter import report_names

_logger = logging.getLogger("discord_bot.services.ticket_sync")

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
DEFAULT_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0, 2.0)
# Messages checked against the archive per API call (Discord's own history page size).
BACKFILL_PAGE_SIZE = 100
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
        name_reporter: Any = None,
    ) -> None:
        self._api = api_client
        self._names = name_reporter
        self._delays = tuple(retry_delays)
        self._sleep = sleep
        self._backfill_lock = asyncio.Lock()
        self._closed_notified: set[int] = set()
        # Attachments the API refused for good (type or size): backfill does not download them again.
        self._refused_attachment_ids: set[str] = set()

    def forget_closed_notice(self, channel_id: int) -> None:
        """The ticket was reopened: if it is closed again, say so again."""
        self._closed_notified.discard(channel_id)

    async def _tell_ticket_is_closed(self, message: discord.Message) -> None:
        """Someone wrote in a ticket channel that was closed (renamed closed-...): the message is
        not archived, so say so once per channel instead of dropping it silently."""
        name = getattr(message.channel, "name", "")
        if not isinstance(name, str):
            return
        channel_id = message.channel.id
        if not name.startswith("closed-") or channel_id in self._closed_notified:
            return
        self._closed_notified.add(channel_id)
        try:
            await message.channel.send(
                "This ticket is closed, so new messages here aren't saved. "
                "Please open a new ticket from the support panel.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            _logger.warning("closed_ticket_notice_failed", exc_info=True)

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
                if not replay:
                    await self._tell_ticket_is_closed(message)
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
                    if not replay:  # e.g. the API refuses messages for a closed ticket
                        await self._tell_ticket_is_closed(message)
                    return SyncOutcome(is_ticket_channel=True, complete=True)
            is_ticket_channel = True
            # Names only of people who write in tickets: not of everyone in the server.
            if result.ok and not replay:
                await report_names(self._names, message.guild, message.author)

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
            if not replay:
                await report_names(self._names, message.guild, message.author)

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
        """Re-reads every open ticket channel of `guild` from the look-back point to the present.
        Returns the number of messages replayed. Safe to run at any time and concurrently with
        live traffic."""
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
            try:
                page: list[discord.Message] = []
                # limit=None: discord.py fetches 100 at a time until the present, however many
                # messages (bots' included) arrived since the look-back point.
                async for message in channel.history(limit=None, after=after, oldest_first=True):
                    if message.author.bot:
                        continue
                    page.append(message)
                    if len(page) == BACKFILL_PAGE_SIZE:
                        replayed += await self._replay_page(ticket.discord_channel_id, page)
                        page = []
                if page:
                    replayed += await self._replay_page(ticket.discord_channel_id, page)
            except discord.HTTPException:
                _logger.warning(
                    "ticket_backfill_channel_failed", extra={"discord_channel_id": ticket.discord_channel_id}
                )
        if replayed:
            _logger.info("ticket_backfill_replayed", extra={"discord_guild_id": str(guild.id), "count": replayed})
        return replayed

    async def _replay_page(self, discord_channel_id: str, page: list[discord.Message]) -> int:
        """Ask the API which of this page's messages and attachments it holds; replay the rest."""
        held = await _with_retry(
            lambda: self._api.archived_ids(
                discord_channel_id=discord_channel_id,
                message_ids=[str(m.id) for m in page],
                attachment_ids=[str(a.id) for m in page for a in m.attachments],
            ),
            delays=self._delays,
            sleep=self._sleep,
        )
        if not held.ok:
            # Without knowing what is held we would re-download every attachment: leave this page
            # to the next pass rather than replaying it blindly.
            _logger.warning("ticket_backfill_page_check_failed", extra={"discord_channel_id": discord_channel_id})
            return 0
        replayed = 0
        for message in page:
            text_archived = str(message.id) in held.message_ids
            attachments_done = all(
                str(a.id) in held.attachment_ids or str(a.id) in self._refused_attachment_ids
                for a in message.attachments
            )
            if (text_archived or not message.content.strip()) and attachments_done:
                continue
            await self.sync_message(
                message, replay=True, text_archived=text_archived, archived_attachment_ids=held.attachment_ids,
            )
            replayed += 1
        return replayed

    async def backfill_all(self, guilds: Sequence[discord.Guild]) -> int:
        if self._backfill_lock.locked():
            return 0  # a pass is already running; the next one picks up anything new
        async with self._backfill_lock:
            total = 0
            for guild in guilds:
                total += await self.backfill_guild(guild)
            return total
