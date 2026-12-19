"""Is the support pipeline working? A status for managers, and alerts when it isn't.

The Discord bot asks the API for website replies every few seconds; each time, the servers it
asked for are recorded as seen (at most every 30 seconds per server). From that and the reply
queue:

- bot_down: the bot hasn't been seen for 5 minutes (it was seen before);
- replies_stuck: a website reply has waited more than 5 minutes to reach Discord;
- server_errors: 5 or more unexpected server errors (500s) in this organization's requests in
  the last 15 minutes; it clears after 15 minutes without one. Errors are kept 30 days.

Every minute each organization with a bot is checked. When a problem starts, the owner and
admins (organization:update) get an in-app notification and an email, once; when it clears,
another saying so. Open problems are kept in ticket_system.ops_alerts (one per kind), so a
restart or a second API replica doesn't send them again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.platform_core.logging.logger import get_logger
from app.platform_core.notifications.dispatcher import NotificationChannel, NotificationRequest
from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError

_logger = get_logger("ticket_system.ops")

QUIET_LIMIT = timedelta(minutes=5)
ERROR_WINDOW = timedelta(minutes=15)
ERROR_THRESHOLD = 5
ERROR_RETENTION = timedelta(days=30)

_MESSAGES = {
    "bot_down": (
        "GuildDesk: the Discord bot has stopped",
        "The Discord bot hasn't contacted GuildDesk for over 5 minutes, so new tickets and replies "
        "aren't going through. Check that the pilot (or the bot) is running.",
        "GuildDesk: the Discord bot is back",
        "The Discord bot is contacting GuildDesk again.",
    ),
    "replies_stuck": (
        "GuildDesk: replies are waiting to reach Discord",
        "A reply written on the website has been waiting over 5 minutes to be posted in Discord.",
        "GuildDesk: replies are reaching Discord again",
        "No reply is waiting more than 5 minutes any more.",
    ),
    "server_errors": (
        "GuildDesk: the server is failing requests",
        "GuildDesk answered several requests from your organization with an unexpected error in the "
        "last 15 minutes. Check the API logs (pilot logs) for unhandled_exception; each error carries "
        "a correlation id.",
        "GuildDesk: server errors have stopped",
        "No unexpected server error for 15 minutes.",
    ),
}


@dataclass
class OpsStatus:
    bot_last_seen_at: datetime | None
    bot_ok: bool | None  # None: no bot has contacted this organization yet
    replies_waiting: int
    oldest_waiting_since: datetime | None
    replies_failed_last_day: int
    open_alerts: dict[str, datetime] = field(default_factory=dict)
    server_errors_last_day: int = 0
    server_errors_recent: int = 0  # in the last ERROR_WINDOW


class OpsMonitorService:
    def __init__(self, *, uow_factory, permission_checker, members, notification_dispatcher=None) -> None:
        self._uow_factory = uow_factory
        self._checker = permission_checker
        self._members = members
        self._notifications = notification_dispatcher

    async def _is_manager(self, org_id, user_id) -> bool:
        return await self._checker.has_permission(user_id=user_id, org_id=org_id, resource="organization",
                                                  action="update")

    async def status(self, *, org_id: OrgId, actor_user_id: UserId, now: datetime | None = None) -> OpsStatus:
        if not await self._is_manager(org_id, actor_user_id):
            raise InsufficientTicketPermissionError("organization:update")
        return await self._status(org_id, now or utcnow())

    async def _status(self, org_id, now: datetime) -> OpsStatus:
        async with self._uow_factory() as uow:
            seen = await uow.ops.bot_last_seen(org_id)
            waiting, oldest, failed = await uow.ops.delivery_backlog(org_id, since=now - timedelta(days=1))
            alerts = await uow.ops.open_alerts(org_id)
            errors_day = await uow.ops.server_errors_since(org_id, now - timedelta(days=1))
            errors_recent = await uow.ops.server_errors_since(org_id, now - ERROR_WINDOW)
        return OpsStatus(
            bot_last_seen_at=seen, bot_ok=None if seen is None else now - seen <= QUIET_LIMIT,
            replies_waiting=waiting, oldest_waiting_since=oldest, replies_failed_last_day=failed,
            open_alerts=alerts, server_errors_last_day=errors_day, server_errors_recent=errors_recent,
        )

    async def record_server_error(self, *, org_id: OrgId | None, method: str, route: str, error_type: str,
                                  correlation_id: str | None, now: datetime | None = None) -> None:
        """Called by the global error handler for every unexpected 500 (best effort)."""
        async with self._uow_factory() as uow:
            await uow.ops.record_server_error(org_id=org_id, at=now or utcnow(), method=method, route=route,
                                              error_type=error_type, correlation_id=correlation_id)
            await uow.commit()

    async def check_all(self, now: datetime | None = None) -> int:
        """The scheduled check. Returns how many notices were sent out (problems and recoveries)."""
        now = now or utcnow()
        async with self._uow_factory() as uow:
            await uow.ops.prune_server_errors(now - ERROR_RETENTION)
            orgs = set(await uow.ops.orgs_with_a_bot())
            orgs |= set(await uow.ops.orgs_with_server_errors(now - ERROR_WINDOW))
            orgs |= set(await uow.ops.orgs_with_open_alerts())
            await uow.commit()
        sent = 0
        for org_id in orgs:
            try:
                sent += await self._check(OrgId(org_id), now)
            except Exception:  # noqa: BLE001 - one organization's problem never stops the others
                await _logger.aexception("ops_check_failed", org_id=str(org_id))
        return sent

    async def _check(self, org_id: OrgId, now: datetime) -> int:
        status = await self._status(org_id, now)
        problems = {
            "bot_down": status.bot_ok is False,
            "replies_stuck": status.oldest_waiting_since is not None
            and now - status.oldest_waiting_since > QUIET_LIMIT,
            # Opens at the threshold; stays open until a whole window passes without an error.
            "server_errors": status.server_errors_recent >= ERROR_THRESHOLD
            or ("server_errors" in status.open_alerts and status.server_errors_recent > 0),
        }
        changes = []
        async with self._uow_factory() as uow:
            for kind, failing in problems.items():
                if failing and kind not in status.open_alerts:
                    if await uow.ops.open_alert(org_id=org_id, kind=kind, at=now):
                        changes.append((kind, True))
                elif not failing and kind in status.open_alerts:
                    if await uow.ops.close_alert(org_id=org_id, kind=kind, at=now):
                        changes.append((kind, False))
            await uow.commit()
        for kind, started in changes:
            await _logger.awarning("ops_alert_" + ("opened" if started else "closed"), org_id=str(org_id), kind=kind)
            await self._tell_managers(org_id, kind, started)
        return len(changes)

    async def _tell_managers(self, org_id: OrgId, kind: str, started: bool) -> None:
        if self._notifications is None:
            return
        subject, body = (_MESSAGES[kind][0], _MESSAGES[kind][1]) if started else (_MESSAGES[kind][2], _MESSAGES[kind][3])
        for user_id, email, _ in await self._members.active_members(org_id=org_id):
            if not await self._is_manager(org_id, user_id):
                continue
            for channel in (NotificationChannel.IN_APP, NotificationChannel.EMAIL):
                try:
                    await self._notifications.dispatch(NotificationRequest(
                        org_id=org_id, channel=channel, recipient=email, recipient_user_id=user_id,
                        subject=subject, body=body if channel == NotificationChannel.IN_APP else f"<p>{body}</p>",
                        in_app_body=body, metadata={"kind": f"ops_{kind}", "started": started},
                    ))
                except Exception:  # noqa: BLE001 - try the others; it's logged
                    await _logger.aexception("ops_alert_notify_failed", user_id=str(user_id), channel=channel.value)
