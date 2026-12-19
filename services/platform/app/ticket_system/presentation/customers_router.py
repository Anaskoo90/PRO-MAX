"""Customers: who opened tickets or bought, with their tickets, orders and what they paid.
A customer's tickets and orders are the ticket and order lists filtered by
`opener_discord_user_id` / `customer_discord_user_id`."""

from __future__ import annotations

from datetime import datetime

from fastapi import Depends, Path, Query
from pydantic import BaseModel

from app.platform_core.api.pagination import PageParams, page_params
from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse, PagedResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.platform_core.shared_kernel.dtos import PagedResult
from app.ticket_system.application.customers import CustomerService, CustomerSummary
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["customers"])


class CustomerResponse(BaseModel):
    discord_user_id: str
    display_name: str | None
    tickets: int
    open_tickets: int
    orders: int
    paid: dict[str, str]  # net per currency: payments minus refunds
    first_seen_at: datetime | None
    last_seen_at: datetime | None


def _response(c: CustomerSummary) -> CustomerResponse:
    return CustomerResponse(
        discord_user_id=c.discord_user_id, display_name=c.display_name, tickets=c.tickets,
        open_tickets=c.open_tickets, orders=c.orders, paid={k: f"{v:.2f}" for k, v in c.paid.items()},
        first_seen_at=c.first_seen_at, last_seen_at=c.last_seen_at,
    )


def _org(org_id: str, claims: TokenClaims):
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    return parsed


@router.get("/organizations/{org_id}/customers", response_model=PagedResponse[CustomerResponse])
async def list_customers(
    org_id: str,
    page: PageParams = Depends(page_params),
    q: str | None = Query(default=None, max_length=100),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: CustomerService = Depends(deps.get_customer_service),
) -> PagedResponse[CustomerResponse]:
    customers, total = await service.list(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, search=q,
        page=page.page, page_size=page.page_size,
    )
    return PagedResponse.from_paged_result(
        PagedResult(items=[_response(c) for c in customers], total=total, page=page.page, page_size=page.page_size)
    )


@router.get("/organizations/{org_id}/customers/{discord_user_id}", response_model=DataResponse[CustomerResponse])
async def get_customer(
    org_id: str,
    discord_user_id: str = Path(pattern=r"^[0-9]{1,32}$"),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: CustomerService = Depends(deps.get_customer_service),
) -> DataResponse[CustomerResponse]:
    customer = await service.get(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, discord_user_id=discord_user_id,
    )
    return DataResponse(data=_response(customer))
