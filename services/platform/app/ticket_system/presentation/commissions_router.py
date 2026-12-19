"""Commissions API: rules per staff member, monthly statements (JSON and CSV), approval."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import Depends, Query, Response
from pydantic import BaseModel, Field

from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.ticket_system.application.commissions import CommissionRuleDTO, CommissionService, Statement
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["commissions"])
_MONTH = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class SetRuleRequest(BaseModel):
    kind: Literal["percent", "fixed"]
    value: str = Field(pattern=r"^\d{1,8}(\.\d{1,2})?$")
    currency: str | None = Field(default=None, min_length=3, max_length=3)


class RuleResponse(BaseModel):
    user_id: UUID
    kind: str
    value: str
    currency: str | None
    updated_at: datetime


class LineResponse(BaseModel):
    order_id: UUID
    order_number: int
    title: str
    amount: str
    currency: str
    commission_amount: str
    commission_currency: str
    paid_at: datetime  # when this payment or refund was recorded
    refunded: bool  # this line is a refund (its commission is negative)
    method: str | None = None
    order_amount: str | None = None


class StatementResponse(BaseModel):
    user_id: UUID
    lines: list[LineResponse]
    totals: dict[str, str]
    sales: dict[str, str]
    refunded: dict[str, str]
    approved_at: datetime | None
    approved_by_user_id: UUID | None
    approved_totals: dict[str, str] | None
    changed_since_approval: bool


class ApproveRequest(BaseModel):
    user_id: UUID
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


def _org(org_id: str, claims: TokenClaims) -> UUID:
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    return parsed


def _money(values: dict) -> dict[str, str]:
    return {k: f"{v:.2f}" for k, v in sorted(values.items())}


def _rule(dto: CommissionRuleDTO) -> RuleResponse:
    return RuleResponse(user_id=dto.user_id, kind=dto.kind, value=f"{dto.value:.2f}", currency=dto.currency,
                        updated_at=dto.updated_at)


def _statement(s: Statement) -> StatementResponse:
    return StatementResponse(
        user_id=s.user_id,
        lines=[LineResponse(order_id=l.order_id, order_number=l.order_number, title=l.title, amount=f"{l.amount:.2f}",
                            currency=l.currency, commission_amount=f"{l.commission_amount:.2f}",
                            commission_currency=l.commission_currency, paid_at=l.paid_at, refunded=l.refunded,
                            method=l.method,
                            order_amount=f"{l.order_amount:.2f}" if l.order_amount is not None else None)
               for l in s.lines],
        totals=_money(s.totals), sales=_money(s.sales), refunded=_money(s.refunded), approved_at=s.approved_at,
        approved_by_user_id=s.approved_by_user_id, approved_totals=s.approved_totals,
        changed_since_approval=s.changed_since_approval,
    )


@router.get("/organizations/{org_id}/commissions/rules", response_model=DataResponse[list[RuleResponse]])
async def list_rules(org_id: str, claims: TokenClaims = Depends(deps.get_current_user_claims),
                     service: CommissionService = Depends(deps.get_commission_service)):
    rules = await service.list_rules(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id)
    return DataResponse(data=[_rule(r) for r in rules])


@router.put("/organizations/{org_id}/commissions/rules/{user_id}", response_model=DataResponse[RuleResponse])
async def set_rule(org_id: str, user_id: str, request: SetRuleRequest,
                   claims: TokenClaims = Depends(deps.get_current_user_claims),
                   service: CommissionService = Depends(deps.get_commission_service)):
    rule = await service.set_rule(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                  user_id=path_uuid(user_id), kind=request.kind, value=request.value,
                                  currency=request.currency)
    return DataResponse(data=_rule(rule))


@router.delete("/organizations/{org_id}/commissions/rules/{user_id}", status_code=204)
async def delete_rule(org_id: str, user_id: str, claims: TokenClaims = Depends(deps.get_current_user_claims),
                      service: CommissionService = Depends(deps.get_commission_service)) -> Response:
    await service.delete_rule(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, user_id=path_uuid(user_id))
    return Response(status_code=204)


@router.get("/organizations/{org_id}/commissions/statements", response_model=DataResponse[list[StatementResponse]])
async def statements(org_id: str, month: str = _MONTH, claims: TokenClaims = Depends(deps.get_current_user_claims),
                     service: CommissionService = Depends(deps.get_commission_service)):
    result = await service.statements(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, month=month)
    return DataResponse(data=[_statement(s) for s in result])


@router.get("/organizations/{org_id}/commissions/statements.csv")
async def statements_csv(org_id: str, month: str = _MONTH, claims: TokenClaims = Depends(deps.get_current_user_claims),
                         service: CommissionService = Depends(deps.get_commission_service)) -> Response:
    result = await service.statements(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, month=month)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["user_id", "order_number", "title", "recorded_at", "kind", "method", "amount", "currency",
                     "commission", "commission_currency"])
    for s in result:
        for l in s.lines:
            title = l.title if not l.title[:1] in ("=", "+", "-", "@") else "'" + l.title  # no spreadsheet formulas
            writer.writerow([s.user_id, l.order_number, title, l.paid_at.isoformat(),
                             "refund" if l.refunded else "payment", l.method or "", f"{l.amount:.2f}", l.currency,
                             f"{l.commission_amount:.2f}", l.commission_currency])
    return Response(
        content="﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="commissions-{month}.csv"'},
    )


@router.post("/organizations/{org_id}/commissions/approvals", response_model=DataResponse[StatementResponse])
async def approve(org_id: str, request: ApproveRequest, claims: TokenClaims = Depends(deps.get_current_user_claims),
                  service: CommissionService = Depends(deps.get_commission_service)):
    statement = await service.approve(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                      user_id=request.user_id, month=request.month)
    return DataResponse(data=_statement(statement))
