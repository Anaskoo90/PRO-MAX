"""Tell GuildDesk the display names of the people the bot sees in tickets.

The archive stores Discord user IDs; with the names, the site shows "Mo" instead of
"Discord user 1234...". A name is sent once and again only when it changes or an hour has
passed, so a busy ticket doesn't call the API on every message. Failures are logged and
ignored: a missing name never blocks a ticket action.
"""

from __future__ import annotations

import logging
import time
from typing import Any

_logger = logging.getLogger(__name__)
_RESEND_AFTER_SECONDS = 3600.0


def display_name(user: Any) -> str | None:
    """Server nickname, else global display name, else username (discord.py's display_name)."""
    name = getattr(user, "display_name", None) or getattr(user, "name", None)
    return str(name) if name else None


class NameReporter:
    def __init__(self, api_client: Any, *, clock=time.monotonic) -> None:
        self._api = api_client
        self._clock = clock
        self._sent: dict[tuple[str, str], tuple[str, float]] = {}

    async def seen(self, guild: Any, *users: Any) -> None:
        if guild is None:
            return
        guild_id = str(guild.id)
        now = self._clock()
        names: dict[str, str] = {}
        for user in users:
            if user is None or getattr(user, "bot", False):
                continue
            name = display_name(user)
            if not name:
                continue
            key = (guild_id, str(user.id))
            last = self._sent.get(key)
            if last is not None and last[0] == name and now - last[1] < _RESEND_AFTER_SECONDS:
                continue
            names[str(user.id)] = name
        if not names:
            return
        try:
            ok = await self._api.remember_member_names(discord_guild_id=guild_id, names=names)
        except Exception:  # noqa: BLE001 - a name is never worth failing a ticket action
            _logger.warning("member_names_report_failed", exc_info=True)
            return
        if ok:
            for user_id, name in names.items():
                self._sent[(guild_id, user_id)] = (name, now)


async def report_names(reporter: Any, guild: Any, *users: Any) -> None:
    """Report if a NameReporter is configured (test doubles of the bot may not have one)."""
    if isinstance(reporter, NameReporter):
        await reporter.seen(guild, *users)
