"""Handing tickets over at the end of a shift, and sharing new ones out among who is on shift.

Off by default; a manager (organization:update) turns it on for the organization. Then, every
minute (and when a manager asks for it now):

- Hand over: a claimed ticket whose holder has shifts in the schedule but isn't on one now
  (their shift ended, or they are on approved leave) goes to someone on shift.
- Share out: a ticket nobody has claimed yet goes to someone on shift, oldest ticket first.

"Someone on shift" is a member whose shift is running now (on its own clock, not on leave) and
who linked their Discord account, since in Discord a ticket is held by a Discord account. Each
ticket goes to whoever holds the fewest open tickets at that moment (ties broken the same way
every time), so work spreads evenly. Holders with no shifts
in the schedule are never touched: the schedule only governs the people it lists. Nobody on
shift: tickets stay as they are until someone is.

Each move is audit-logged (ticket_handed_over / ticket_auto_assigned), told in the ticket's
Discord channel through the bot, and in the new holder's in-app notifications.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.platform_core.events.integration_event import append_domain_events_to_outbox
from app.platform_core.logging.logger import get_logger
from app.platform_core.notifications.dispatcher import NotificationChannel, NotificationRequest
from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.staffing import StaffingService
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.entities import TicketMessage, TicketStatus
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError
from app.ticket_system.domain.value_objects import TicketActor

_logger = get_logger("ticket_system.distribution")


@dataclass(frozen=True, slots=True)
class Move:
    ticket_id: UUID
    ticket_number: int
    kind: str  # "handed_over" or "assigned"
    from_user_id: UUID | None
    to_user_id: UUID


class DistributionService:
    def __init__(self, *, uow_factory, permission_checker, member_links, members, notification_dispatcher=None) -> None:
        self._uow_factory = uow_factory
        self._checker = permission_checker
        self._tickets = TicketAuthorization(permission_checker=permission_checker)
        self._links = member_links
        self._members = members
        self._notifications = notification_dispatcher

    async def _assert_manager(self, org_id: OrgId, user_id: UserId) -> None:
        if not await self._checker.has_permission(user_id=user_id, org_id=org_id, resource="organization",
                                                  action="update"):
            raise InsufficientTicketPermissionError("organization:update")

    async def is_enabled(self, *, org_id: OrgId, actor_user_id: UserId) -> bool:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            return await uow.staffing.auto_assign_enabled(org_id)

    async def set_enabled(self, *, org_id: OrgId, actor_user_id: UserId, enabled: bool) -> bool:
        await self._assert_manager(org_id, actor_user_id)
        async with self._uow_factory() as uow:
            await uow.staffing.set_auto_assign(org_id=org_id, enabled=enabled, by_user_id=actor_user_id, at=utcnow())
            await uow.audit_logs.add(TicketAuditLogRecord.create(
                org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action="auto_assign_changed",
                actor_user_id=actor_user_id, resource_type="staffing_settings", resource_id=str(org_id),
                metadata={"enabled": enabled},
            ))
            await uow.commit()
        return enabled

    async def run_now(self, *, org_id: OrgId, actor_user_id: UserId, now: datetime | None = None) -> list[Move]:
        """A manager asks for a pass now (it also runs by itself every minute when enabled)."""
        await self._assert_manager(org_id, actor_user_id)
        return await self._run_org(org_id, now or utcnow())

    async def run_all(self, now: datetime | None = None) -> int:
        """The scheduled pass over every organization that turned it on."""
        async with self._uow_factory() as uow:
            orgs = await uow.staffing.orgs_with_auto_assign()
        moved = 0
        for org_id in orgs:
            try:
                moved += len(await self._run_org(OrgId(org_id), now or utcnow()))
            except Exception:  # noqa: BLE001 - one organization's problem never stops the others
                await _logger.aexception("auto_assign_failed", org_id=str(org_id))
        return moved

    async def _run_org(self, org_id: OrgId, now: datetime) -> list[Move]:
        discord_of = await self._links.discord_accounts(org_id=org_id)
        user_of = {discord: user for user, discord in discord_of.items()}
        moves: list[Move] = []
        notices: list[tuple[UUID, int, str]] = []
        async with self._uow_factory() as uow:
            if not await uow.staffing.try_lock(f"ticket_system.auto_assign:{org_id}"):
                return []  # another replica is doing this organization right now
            shifts = await uow.staffing.list_shifts(org_id)
            scheduled = {s.user_id for s in shifts}
            on_shift = {s.user_id for s in await StaffingService._running(uow, org_id, now)}
            candidates = sorted(u for u in on_shift if u in discord_of)
            tickets = await uow.tickets.list_open_or_claimed(org_id)
            load = {u: 0 for u in candidates}
            for t in tickets:
                holder = user_of.get(t.claimed_by_discord_user_id) if t.status == TicketStatus.CLAIMED else None
                if holder in load:
                    load[holder] += 1
            if not candidates:
                return []

            def least_loaded(excluding: UUID | None) -> UUID | None:
                pool = [u for u in candidates if u != excluding]
                return min(pool, key=lambda u: (load[u], str(u))) if pool else None

            for ticket in tickets:
                if ticket.status == TicketStatus.CLAIMED:
                    holder = user_of.get(ticket.claimed_by_discord_user_id) or ticket.claimed_by_user_id
                    if holder is None or holder not in scheduled or holder in on_shift:
                        continue
                    to = least_loaded(excluding=holder)
                    if to is None:
                        continue
                    ticket.transfer(new_claimant=TicketActor(discord_user_id=discord_of[to], user_id=UserId(to)))
                    moves.append(Move(ticket.id, ticket.ticket_number, "handed_over", holder, to))
                else:
                    to = least_loaded(excluding=None)
                    ticket.claim(claimant=TicketActor(discord_user_id=discord_of[to], user_id=UserId(to)))
                    moves.append(Move(ticket.id, ticket.ticket_number, "assigned", None, to))
                load[to] += 1
                await uow.tickets.update(ticket)
                move = moves[-1]
                text = await self._channel_notice(org_id, move)
                # Told in the ticket's Discord channel through the bot (see reply delivery).
                await uow.ticket_messages.add(TicketMessage.create(
                    org_id=org_id, ticket_id=ticket.id, author=TicketActor(user_id=UserId(to)), body=text,
                    deliver_to_discord=True,
                ))
                await uow.audit_logs.add(TicketAuditLogRecord.create(
                    org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE,
                    action="ticket_handed_over" if move.kind == "handed_over" else "ticket_auto_assigned",
                    actor_user_id=None, resource_type="ticket", resource_id=str(ticket.id),
                    metadata={"to_user_id": str(to), "from_user_id": str(move.from_user_id) if move.from_user_id else None,
                              "claimed_by_discord_user_id": discord_of[to]},
                ))
                await append_domain_events_to_outbox(uow.outbox, ticket.pull_domain_events(), org_id=org_id)
                notices.append((to, ticket.ticket_number, ticket.title))
            await uow.commit()
        for to, number, title in notices:
            await self._notify(org_id, to, number, title)
        return moves

    async def _name(self, org_id: OrgId, user_id: UUID | None) -> str:
        member = await self._members.active_member(org_id=org_id, user_id=user_id) if user_id else None
        return member[1] if member else "A teammate"

    async def _channel_notice(self, org_id: OrgId, move: Move) -> str:
        new = await self._name(org_id, move.to_user_id)
        if move.kind == "handed_over":
            old = await self._name(org_id, move.from_user_id)
            return f"↪️ {old}'s shift has ended: {new} is looking after this ticket now."
        return f"📥 {new} is on shift and is looking after this ticket."

    async def _notify(self, org_id: OrgId, user_id: UUID, number: int, title: str) -> None:
        if self._notifications is None:
            return
        member = await self._members.active_member(org_id=org_id, user_id=user_id)
        if member is None:
            return
        subject = f"Ticket #{number} is yours now"
        try:
            await self._notifications.dispatch(NotificationRequest(
                org_id=org_id, channel=NotificationChannel.IN_APP, recipient=member[0], recipient_user_id=user_id,
                subject=subject, body=title, in_app_body=title,
                metadata={"kind": "ticket_assigned", "ticket_number": number},
            ))
        except Exception:  # noqa: BLE001 - a failed notification never undoes the move
            await _logger.aexception("auto_assign_notify_failed", user_id=str(user_id))
