"""How urgent a ticket is, and asking a particular member to look at it (escalation).

Both are staff actions (ticket:claim, like resolving). An escalation goes to an active member
of the same organization and tells them in their in-app notifications; it ends when that
member, or a ticket manager (ticket:manage_categories), marks it handled. Every change is
audit-logged. Closed tickets can't be changed.
"""

from __future__ import annotations

from app.platform_core.logging.logger import get_logger
from app.platform_core.notifications.dispatcher import NotificationChannel, NotificationRequest
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.dtos import TicketDTO
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.application.ticket_lifecycle import _to_dto
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.entities import Ticket, TicketPriority
from app.ticket_system.domain.exceptions import EscalationTargetNotMemberError, TicketNotFoundError

_logger = get_logger("ticket_system.triage")


class TicketTriageService:
    def __init__(
        self, *, uow_factory, permission_checker: OrgPermissionCheckerPort, members, notification_dispatcher=None,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorization = TicketAuthorization(permission_checker=permission_checker)
        self._members = members
        self._notifications = notification_dispatcher

    async def set_priority(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, priority: TicketPriority,
    ) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        async with self._uow_factory() as uow:
            ticket = await self._get(uow, ticket_id=ticket_id, org_id=org_id)
            before = ticket.priority
            if ticket.set_priority(priority):
                await uow.tickets.update(ticket)
                await self._audit(uow, ticket, "ticket_priority_changed", actor_user_id,
                                  {"from": before.value, "to": priority.value})
                await uow.commit()
            return _to_dto(ticket)

    async def escalate(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId, to_user_id: UserId, reason: str,
    ) -> TicketDTO:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="claim")
        async with self._uow_factory() as uow:
            ticket = await self._get(uow, ticket_id=ticket_id, org_id=org_id)  # the ticket first
            target = await self._members.active_member(org_id=org_id, user_id=to_user_id)
            if target is None:
                raise EscalationTargetNotMemberError()
            ticket.escalate(by_user_id=actor_user_id, to_user_id=to_user_id, reason=reason)
            await uow.tickets.update(ticket)
            await self._audit(uow, ticket, "ticket_escalated", actor_user_id,
                              {"escalated_to_user_id": str(to_user_id)})
            await uow.commit()
        await self._notify(ticket, actor_user_id=actor_user_id, target=target)
        return _to_dto(ticket)

    async def clear_escalation(self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId) -> TicketDTO:
        # Read first so the member it was escalated to needs no further permission.
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            ticket = await self._get(uow, ticket_id=ticket_id, org_id=org_id)
            if ticket.escalated_to_user_id != actor_user_id:
                # Someone else's escalation: only ticket managers (owner and admins by default).
                await self._authorization.assert_permission(
                    org_id=org_id, user_id=actor_user_id, action="manage_categories"
                )
            ticket.clear_escalation()
            await uow.tickets.update(ticket)
            await self._audit(uow, ticket, "ticket_escalation_cleared", actor_user_id, {})
            await uow.commit()
            return _to_dto(ticket)

    async def _get(self, uow, *, ticket_id: EntityId, org_id: OrgId) -> Ticket:
        ticket = await uow.tickets.get_by_id(ticket_id)
        if ticket is None or ticket.org_id != org_id:
            raise TicketNotFoundError(ticket_id)
        return ticket

    async def _audit(self, uow, ticket: Ticket, action: str, actor_user_id: UserId, metadata: dict) -> None:
        await uow.audit_logs.add(
            TicketAuditLogRecord.create(
                org_id=ticket.org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action=action,
                actor_user_id=actor_user_id, resource_type="ticket", resource_id=str(ticket.id), metadata=metadata,
            )
        )

    async def _notify(self, ticket: Ticket, *, actor_user_id: UserId, target: tuple[str, str]) -> None:
        if self._notifications is None:
            return
        actor = await self._members.active_member(org_id=ticket.org_id, user_id=actor_user_id)
        actor_name = actor[1] if actor else "A teammate"
        subject = f"{actor_name} escalated ticket #{ticket.ticket_number} to you"
        body = f"{ticket.title}\n{ticket.escalation_reason}"
        try:
            await self._notifications.dispatch(
                NotificationRequest(
                    org_id=ticket.org_id, channel=NotificationChannel.IN_APP, recipient=target[0],
                    recipient_user_id=ticket.escalated_to_user_id, subject=subject, body=body, in_app_body=body,
                    metadata={"ticket_id": str(ticket.id), "kind": "ticket_escalated"},
                )
            )
        except Exception:  # noqa: BLE001 - a failed notification never undoes the escalation
            await _logger.aexception("ticket_escalation_notify_failed", ticket_id=str(ticket.id))
