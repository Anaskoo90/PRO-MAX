"""A ticket's activity history, from the ticket system's audit records.

Shows the ticket's own changes (opened, claimed, transferred, resolved, closed, reopened,
priority, escalation) and those of the orders made for it (changes, payments, refunds). Messages and attachments are left
out: the ticket page shows them already. Only the details below are passed on, so nothing
else recorded in the audit log reaches the page.
"""

from __future__ import annotations

from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.dtos import TicketTimelineEntryDTO
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.domain.exceptions import TicketNotFoundError

# action -> the details shown for it
TIMELINE_DETAILS: dict[str, tuple[str, ...]] = {
    "ticket_created": ("opener_discord_user_id", "opener_user_id"),
    "ticket_claimed": ("claimed_by_discord_user_id",),
    "ticket_unclaimed": (),
    "ticket_transferred": ("claimed_by_discord_user_id",),
    "ticket_handed_over": ("to_user_id", "from_user_id"),
    "ticket_auto_assigned": ("to_user_id",),
    "ticket_resolved": ("resolved_by_discord_user_id",),
    "ticket_reopened": ("was_closed",),
    "ticket_closed": ("closed_by_discord_user_id",),
    "ticket_priority_changed": ("from", "to"),
    "ticket_escalated": ("escalated_to_user_id",),
    "ticket_escalation_cleared": (),
    "order_created": ("order_number",),
    "order_updated": ("order_number", "changed", "payment_status", "fulfillment_status"),
    "order_payment_recorded": ("order_number", "amount", "currency", "method", "payment_status"),
    "order_refund_recorded": ("order_number", "amount", "currency", "method", "payment_status"),
    "order_payment_voided": ("order_number", "kind", "amount", "currency", "payment_status"),
}


class TicketTimelineService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort) -> None:
        self._uow_factory = uow_factory
        self._authorization = TicketAuthorization(permission_checker=permission_checker)

    async def timeline(
        self, *, org_id: OrgId, actor_user_id: UserId, ticket_id: EntityId,
    ) -> list[TicketTimelineEntryDTO]:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            ticket = await uow.tickets.get_by_id(ticket_id)
            if ticket is None or ticket.org_id != org_id:
                raise TicketNotFoundError(ticket_id)
            records = await uow.audit_logs.list_for_ticket(org_id, ticket.id, actions=tuple(TIMELINE_DETAILS))
        return [
            TicketTimelineEntryDTO(
                occurred_at=record.occurred_at,
                action=record.action,
                actor_user_id=record.actor_user_id,
                details={
                    key: record.metadata[key]
                    for key in TIMELINE_DETAILS[record.action]
                    if record.metadata.get(key) is not None
                },
            )
            for record in records
        ]
