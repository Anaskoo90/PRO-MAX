"""Orders API (web app): /organizations/{org_id}/orders."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import Depends, Query
from pydantic import BaseModel, Field

from app.platform_core.api.pagination import PageParams, page_params
from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse, PagedResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.platform_core.shared_kernel.dtos import PagedResult
from app.ticket_system.application.orders import OrderDTO, OrderPaymentDTO, OrderService
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["orders"])


class CreateOrderRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(ge=0, le=Decimal("99999999.99"))
    currency: str = Field(min_length=3, max_length=3)
    ticket_id: UUID | None = None
    assignee_user_id: UUID | None = None
    notes: str = Field(default="", max_length=2000)


class UpdateOrderRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Decimal | None = Field(default=None, ge=0, le=Decimal("99999999.99"))
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    payment_status: str | None = None
    fulfillment_status: str | None = None
    notes: str | None = Field(default=None, max_length=2000)
    # Present (even null) = change it; absent = leave it.
    assignee_user_id: UUID | None = None
    ticket_id: UUID | None = None


class OrderResponse(BaseModel):
    id: UUID
    order_number: int
    ticket_id: UUID | None
    customer_discord_user_id: str | None
    title: str
    amount: str  # decimal as text, never a float
    currency: str
    payment_status: str
    fulfillment_status: str
    assignee_user_id: UUID | None
    notes: str
    created_by_user_id: UUID
    created_at: datetime
    updated_at: datetime
    paid_at: datetime | None = None
    commission_user_id: UUID | None = None
    commission_amount: str | None = None
    commission_currency: str | None = None
    amount_paid: str = "0.00"  # received so far, after refunds


class RecordPaymentRequest(BaseModel):
    kind: str = "payment"  # "payment" or "refund"
    amount: Decimal = Field(ge=0, le=Decimal("99999999.99"))
    method: str = "other"  # cash, bank_transfer, card, wallet, paypal, crypto, other
    reference: str | None = Field(default=None, max_length=120)


class OrderPaymentResponse(BaseModel):
    id: UUID
    order_id: UUID
    kind: str
    amount: str
    currency: str
    method: str
    reference: str | None
    recorded_by_user_id: UUID
    recorded_at: datetime
    commission_amount: str | None
    commission_currency: str | None
    voided_at: datetime | None


class PaymentResultResponse(BaseModel):
    order: OrderResponse
    payment: OrderPaymentResponse


def _payment_response(dto: OrderPaymentDTO) -> OrderPaymentResponse:
    return OrderPaymentResponse(
        id=dto.id, order_id=dto.order_id, kind=dto.kind, amount=f"{dto.amount:.2f}", currency=dto.currency,
        method=dto.method, reference=dto.reference, recorded_by_user_id=dto.recorded_by_user_id,
        recorded_at=dto.recorded_at,
        commission_amount=f"{dto.commission_amount:.2f}" if dto.commission_amount is not None else None,
        commission_currency=dto.commission_currency, voided_at=dto.voided_at,
    )


def _to_response(dto: OrderDTO) -> OrderResponse:
    return OrderResponse(
        id=dto.id, order_number=dto.order_number, ticket_id=dto.ticket_id,
        customer_discord_user_id=dto.customer_discord_user_id, title=dto.title, amount=f"{dto.amount:.2f}",
        currency=dto.currency, payment_status=dto.payment_status, fulfillment_status=dto.fulfillment_status,
        assignee_user_id=dto.assignee_user_id, notes=dto.notes, created_by_user_id=dto.created_by_user_id,
        created_at=dto.created_at, updated_at=dto.updated_at, paid_at=dto.paid_at,
        commission_user_id=dto.commission_user_id,
        commission_amount=f"{dto.commission_amount:.2f}" if dto.commission_amount is not None else None,
        commission_currency=dto.commission_currency, amount_paid=f"{dto.amount_paid:.2f}",
    )


def _org(org_id: str, claims: TokenClaims) -> UUID:
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    return parsed


@router.get("/organizations/{org_id}/orders", response_model=PagedResponse[OrderResponse])
async def list_orders(
    org_id: str,
    page: PageParams = Depends(page_params),
    ticket_id: UUID | None = None,
    payment_status: str | None = None,
    fulfillment_status: str | None = None,
    assignee_user_id: UUID | None = None,
    customer_discord_user_id: str | None = Query(default=None, pattern=r"^[0-9]{1,32}$"),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> PagedResponse[OrderResponse]:
    orders, total = await service.search(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, ticket_id=ticket_id,
        payment_status=payment_status, fulfillment_status=fulfillment_status, assignee_user_id=assignee_user_id,
        page=page.page, page_size=page.page_size, customer_discord_user_id=customer_discord_user_id,
    )
    return PagedResponse.from_paged_result(
        PagedResult(items=[_to_response(o) for o in orders], total=total, page=page.page, page_size=page.page_size)
    )


@router.post("/organizations/{org_id}/orders", response_model=DataResponse[OrderResponse], status_code=201)
async def create_order(
    org_id: str,
    request: CreateOrderRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> DataResponse[OrderResponse]:
    order = await service.create(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, title=request.title,
        amount=request.amount, currency=request.currency, ticket_id=request.ticket_id,
        assignee_user_id=request.assignee_user_id, notes=request.notes,
    )
    return DataResponse(data=_to_response(order))


@router.get("/organizations/{org_id}/orders/{order_id}", response_model=DataResponse[OrderResponse])
async def get_order(
    org_id: str,
    order_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> DataResponse[OrderResponse]:
    order = await service.get(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, order_id=path_uuid(order_id))
    return DataResponse(data=_to_response(order))


@router.patch("/organizations/{org_id}/orders/{order_id}", response_model=DataResponse[OrderResponse])
async def update_order(
    org_id: str,
    order_id: str,
    request: UpdateOrderRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> DataResponse[OrderResponse]:
    optional = {name: getattr(request, name) for name in ("assignee_user_id", "ticket_id") if name in request.model_fields_set}
    order = await service.update(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, order_id=path_uuid(order_id),
        title=request.title, amount=request.amount, currency=request.currency,
        payment_status=request.payment_status, fulfillment_status=request.fulfillment_status, notes=request.notes,
        **optional,
    )
    return DataResponse(data=_to_response(order))


# --- Payments ledger -------------------------------------------------------------------


@router.get("/organizations/{org_id}/orders/{order_id}/payments", response_model=DataResponse[list[OrderPaymentResponse]])
async def list_order_payments(
    org_id: str, order_id: str, claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> DataResponse[list[OrderPaymentResponse]]:
    """Every payment and refund recorded for the order, voided ones included, oldest first."""
    entries = await service.list_payments(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, order_id=path_uuid(order_id)
    )
    return DataResponse(data=[_payment_response(e) for e in entries])


@router.post(
    "/organizations/{org_id}/orders/{order_id}/payments", response_model=DataResponse[PaymentResultResponse],
    status_code=201,
)
async def record_order_payment(
    org_id: str, order_id: str, request: RecordPaymentRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> DataResponse[PaymentResultResponse]:
    """Record money received (a payment) or given back (a refund). GuildDesk moves no money."""
    order, entry = await service.record_payment(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, order_id=path_uuid(order_id),
        kind=request.kind, amount=request.amount, method=request.method, reference=request.reference,
    )
    return DataResponse(data=PaymentResultResponse(order=_to_response(order), payment=_payment_response(entry)))


@router.post(
    "/organizations/{org_id}/orders/{order_id}/payments/{payment_id}/void",
    response_model=DataResponse[PaymentResultResponse],
)
async def void_order_payment(
    org_id: str, order_id: str, payment_id: str, claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: OrderService = Depends(deps.get_order_service),
) -> DataResponse[PaymentResultResponse]:
    """Cancel an entry recorded by mistake. It stays in the list, marked void."""
    order, entry = await service.void_payment(
        org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, order_id=path_uuid(order_id),
        payment_id=path_uuid(payment_id),
    )
    return DataResponse(data=PaymentResultResponse(order=_to_response(order), payment=_payment_response(entry)))

