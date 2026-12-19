"""
Bot service authentication: a single static shared secret between the one
trusted GuildDeskBot process and this backend — deliberately not JWT
(there is no human user on this call path) and not a per-guild credential
(the bot has nowhere durable to persist one; see the Discord Setup Wizard
design doc's Permission Model section for the full rationale). Proves only
"this HTTP call came from our bot process" — nothing about which guild or
which Discord user, which is why complete_setup/unlink_guild_by_discord_id
still layer their own checks (a one-time setup code; the bot's own Discord
"Manage Server" gate) on top of this.
"""

from __future__ import annotations

import hmac
import logging

from fastapi import Depends, Header

from app.discord_integration.presentation import deps
from app.platform_core.errors.api_exceptions import UnauthorizedError


_logger = logging.getLogger(__name__)


def require_bot_service_secret(
    x_guilddesk_bot_secret: str | None = Header(default=None),
    expected: str = Depends(deps.get_bot_service_secret),
    previous: str | None = Depends(deps.get_previous_bot_service_secret),
) -> None:
    """The current secret, or - during a rotation - the previous one. Both are compared in
    constant time every call, so timing says nothing about which one matched."""
    if not x_guilddesk_bot_secret:
        raise UnauthorizedError("Missing or invalid bot service secret")
    presented = x_guilddesk_bot_secret.encode()
    current_ok = hmac.compare_digest(presented, expected.encode())
    previous_ok = hmac.compare_digest(presented, previous.encode()) if previous else False
    if current_ok:
        return
    if previous_ok:
        _logger.warning("bot_secret_previous_used")
        return
    raise UnauthorizedError("Missing or invalid bot service secret")
