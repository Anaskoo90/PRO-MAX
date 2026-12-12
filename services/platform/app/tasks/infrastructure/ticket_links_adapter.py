"""Anti-corruption layer: the only place Tasks reads the ticket system, to name and check
link targets with the actor's own permissions (through the ticket system's public services)."""

from __future__ import annotations

from uuid import UUID

from app.platform_core.errors.domain_exceptions import DomainError


class TicketSystemLinkTargets:
    def __init__(self, *, order_service, ticket_service) -> None:
        self._orders = order_service
        self._tickets = ticket_service

    async def describe(self, *, org_id, actor_user_id, kind: str, target_id: UUID) -> str | None:
        try:
            if kind == "order":
                order = await self._orders.get(org_id=org_id, actor_user_id=actor_user_id, order_id=target_id)
                return f"#{order.order_number} {order.title}"
            if kind == "ticket":
                ticket = await self._tickets.get(org_id=org_id, actor_user_id=actor_user_id, ticket_id=target_id)
                return f"#{ticket.ticket_number} {ticket.title}"
        except DomainError:
            return None
        return None
