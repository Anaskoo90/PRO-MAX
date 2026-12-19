"""Monthly report for managers: support team activity, revenue and commissions owed."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Query
from pydantic import BaseModel

from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.ticket_system.application.reports import MonthlyReport, ReportService
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["reports"])


class TicketTotalsResponse(BaseModel):
    opened: int
    closed: int
    open_now: int


class StaffActivityResponse(BaseModel):
    discord_user_id: str | None
    user_id: UUID | None
    closed: int
    resolved: int
    open_now: int
    avg_hours_to_close: float | None


class RevenueResponse(BaseModel):
    currency: str
    payments: int  # payments recorded this month (voided ones left out)
    received: str
    refunds: int  # refunds recorded this month
    refunded: str
    net: str  # received - refunded


class CommissionDueResponse(BaseModel):
    user_id: UUID
    totals: dict[str, str]
    approved: bool


class MonthlyReportResponse(BaseModel):
    month: str
    tickets: TicketTotalsResponse
    staff: list[StaffActivityResponse]
    revenue: list[RevenueResponse]
    commissions: list[CommissionDueResponse]


def _response(r: MonthlyReport) -> MonthlyReportResponse:
    return MonthlyReportResponse(
        month=r.month,
        tickets=TicketTotalsResponse(opened=r.tickets.opened, closed=r.tickets.closed, open_now=r.tickets.open_now),
        staff=[StaffActivityResponse(discord_user_id=s.discord_user_id, user_id=s.user_id, closed=s.closed,
                                     resolved=s.resolved, open_now=s.open_now,
                                     avg_hours_to_close=s.avg_hours_to_close) for s in r.staff],
        revenue=[RevenueResponse(currency=v.currency, payments=v.payments, received=f"{v.received:.2f}",
                                 refunds=v.refunds, refunded=f"{v.refunded:.2f}", net=f"{v.net:.2f}")
                 for v in r.revenue],
        commissions=[CommissionDueResponse(user_id=c.user_id, totals={k: f"{a:.2f}" for k, a in c.totals.items()},
                                           approved=c.approved) for c in r.commissions],
    )


@router.get("/organizations/{org_id}/reports/monthly", response_model=DataResponse[MonthlyReportResponse])
async def monthly_report(
    org_id: str,
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: ReportService = Depends(deps.get_report_service),
) -> DataResponse[MonthlyReportResponse]:
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    report = await service.monthly(org_id=parsed, actor_user_id=claims.subject_user_id, month=month)
    return DataResponse(data=_response(report))
