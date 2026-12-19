"""Customers: the Discord users who opened tickets or have orders, with what they bought and
paid. A customer is identified by their Discord user id within one organization; the name is
the one the bot last saw. Readable by anyone who can read tickets (ticket:read)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.platform_core.errors.domain_exceptions import EntityNotFoundError


@dataclass(frozen=True, slots=True)
class CustomerSummary:
    discord_user_id: str
    display_name: str | None
    tickets: int
    open_tickets: int
    orders: int
    # Net paid per currency: payments minus refunds, voided entries left out.
    paid: dict[str, Decimal] = field(default_factory=dict)
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None


class CustomerQueriesPort(Protocol):
    async def list(
        self, *, org_id: OrgId, search: str | None, offset: int, limit: int,
    ) -> tuple[list[CustomerSummary], int]: ...

    async def get(self, *, org_id: OrgId, discord_user_id: str) -> CustomerSummary | None: ...


class CustomerNotFoundError(EntityNotFoundError):
    def __init__(self, discord_user_id: str) -> None:
        super().__init__("Customer", discord_user_id)


class CustomerService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort) -> None:
        self._uow_factory = uow_factory
        self._authorization = TicketAuthorization(permission_checker=permission_checker)

    async def list(
        self, *, org_id: OrgId, actor_user_id: UserId, search: str | None = None, page: int = 1, page_size: int = 50,
    ) -> tuple[list[CustomerSummary], int]:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            return await uow.customers.list(
                org_id=org_id, search=(search or "").strip() or None,
                offset=(page - 1) * page_size, limit=page_size,
            )

    async def get(self, *, org_id: OrgId, actor_user_id: UserId, discord_user_id: str) -> CustomerSummary:
        await self._authorization.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            customer = await uow.customers.get(org_id=org_id, discord_user_id=discord_user_id)
        if customer is None:
            raise CustomerNotFoundError(discord_user_id)
        return customer
