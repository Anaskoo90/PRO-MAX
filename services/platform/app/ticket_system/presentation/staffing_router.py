"""Shifts, who is on now, and leave requests."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from fastapi import Depends, Query, Response
from pydantic import BaseModel, Field

from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.ticket_system.application.staffing import StaffingService
from app.ticket_system.domain.staffing import LeaveRequest, Shift
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["staffing"])
_TZ = Query(default="UTC", max_length=64)


class ShiftRequest(BaseModel):
    user_id: UUID
    weekday: int = Field(ge=0, le=6)
    start_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # The time zone the times are written in; the web app sends the browser's. Default UTC.
    timezone: str = Field(default="UTC", min_length=1, max_length=64)


class ShiftResponse(BaseModel):
    id: UUID
    user_id: UUID
    weekday: int
    start_time: str
    end_time: str
    timezone: str = "UTC"


class LeaveCreateRequest(BaseModel):
    start_date: date
    end_date: date
    reason: str = Field(default="", max_length=500)


class DecideRequest(BaseModel):
    approved: bool


class LeaveResponse(BaseModel):
    id: UUID
    user_id: UUID
    start_date: date
    end_date: date
    reason: str
    status: str
    created_at: datetime
    decided_by_user_id: UUID | None
    decided_at: datetime | None


def _org(org_id: str, claims: TokenClaims) -> UUID:
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    return parsed


def _shift(s: Shift) -> ShiftResponse:
    return ShiftResponse(id=s.id, user_id=s.user_id, weekday=s.weekday, start_time=s.start_time, end_time=s.end_time,
                         timezone=s.timezone)


def _leave(l: LeaveRequest) -> LeaveResponse:
    return LeaveResponse(id=l.id, user_id=l.user_id, start_date=l.start_date, end_date=l.end_date, reason=l.reason,
                         status=l.status.value, created_at=l.created_at, decided_by_user_id=l.decided_by_user_id,
                         decided_at=l.decided_at)


Service = Depends(deps.get_staffing_service)
Claims = Depends(deps.get_current_user_claims)


@router.get("/organizations/{org_id}/shifts", response_model=DataResponse[list[ShiftResponse]])
async def list_shifts(org_id: str, claims: TokenClaims = Claims, service: StaffingService = Service):
    return DataResponse(data=[_shift(s) for s in await service.list_shifts(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id)])


@router.post("/organizations/{org_id}/shifts", response_model=DataResponse[ShiftResponse], status_code=201)
async def add_shift(org_id: str, request: ShiftRequest, claims: TokenClaims = Claims, service: StaffingService = Service):
    shift = await service.add_shift(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                    user_id=request.user_id, weekday=request.weekday, start_time=request.start_time,
                                    end_time=request.end_time, timezone=request.timezone)
    return DataResponse(data=_shift(shift))


@router.delete("/organizations/{org_id}/shifts/{shift_id}", status_code=204)
async def delete_shift(org_id: str, shift_id: str, claims: TokenClaims = Claims, service: StaffingService = Service) -> Response:
    await service.delete_shift(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, shift_id=path_uuid(shift_id))
    return Response(status_code=204)


@router.get("/organizations/{org_id}/staff/on-now", response_model=DataResponse[list[ShiftResponse]])
async def on_now(org_id: str, tz: str = _TZ, claims: TokenClaims = Claims, service: StaffingService = Service):
    shifts = await service.on_now(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id, tz=tz)
    return DataResponse(data=[_shift(s) for s in shifts])


@router.get("/organizations/{org_id}/leave-requests", response_model=DataResponse[list[LeaveResponse]])
async def list_leave(org_id: str, claims: TokenClaims = Claims, service: StaffingService = Service):
    return DataResponse(data=[_leave(l) for l in await service.list_leave(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id)])


@router.post("/organizations/{org_id}/leave-requests", response_model=DataResponse[LeaveResponse], status_code=201)
async def request_leave(org_id: str, request: LeaveCreateRequest, tz: str = _TZ, claims: TokenClaims = Claims,
                        service: StaffingService = Service):
    leave = await service.request_leave(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                        start_date=request.start_date, end_date=request.end_date,
                                        reason=request.reason, tz=tz)
    return DataResponse(data=_leave(leave))


@router.post("/organizations/{org_id}/leave-requests/{leave_id}/decide", response_model=DataResponse[LeaveResponse])
async def decide_leave(org_id: str, leave_id: str, request: DecideRequest, claims: TokenClaims = Claims,
                       service: StaffingService = Service):
    leave = await service.decide_leave(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                       leave_id=path_uuid(leave_id), approved=request.approved)
    return DataResponse(data=_leave(leave))


@router.post("/organizations/{org_id}/leave-requests/{leave_id}/cancel", response_model=DataResponse[LeaveResponse])
async def cancel_leave(org_id: str, leave_id: str, tz: str = _TZ, claims: TokenClaims = Claims,
                       service: StaffingService = Service):
    leave = await service.cancel_leave(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                       leave_id=path_uuid(leave_id), tz=tz)
    return DataResponse(data=_leave(leave))


class OnNowEntryResponse(BaseModel):
    display_name: str
    start_time: str
    end_time: str
    timezone: str = "UTC"


@router.get(
    "/discord/staff/on-now",
    response_model=DataResponse[list[OnNowEntryResponse]],
    dependencies=[Depends(deps.require_bot_service_secret)],
    tags=["tickets-bot"],
)
async def on_now_for_bot(discord_guild_id: str = Query(min_length=1, max_length=32), tz: str = _TZ,
                         service: StaffingService = Service):
    """Bot-facing: who is on shift now in the organization linked to this Discord server."""
    entries = await service.on_now_for_guild(discord_guild_id=discord_guild_id, tz=tz)
    return DataResponse(data=[OnNowEntryResponse(display_name=e.display_name, start_time=e.start_time,
                                                 end_time=e.end_time, timezone=e.timezone) for e in entries])


# --- Handing over and sharing out tickets by shift -----------------------------------


class AutoAssignSettings(BaseModel):
    enabled: bool


class MoveResponse(BaseModel):
    ticket_id: UUID
    ticket_number: int
    kind: str  # "handed_over" (a shift ended) or "assigned" (an unclaimed ticket)
    from_user_id: UUID | None
    to_user_id: UUID


@router.get("/organizations/{org_id}/staff/auto-assign", response_model=DataResponse[AutoAssignSettings])
async def get_auto_assign(org_id: str, claims: TokenClaims = Claims,
                          service=Depends(deps.get_distribution_service)) -> DataResponse[AutoAssignSettings]:
    enabled = await service.is_enabled(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id)
    return DataResponse(data=AutoAssignSettings(enabled=enabled))


@router.put("/organizations/{org_id}/staff/auto-assign", response_model=DataResponse[AutoAssignSettings])
async def set_auto_assign(org_id: str, request: AutoAssignSettings, claims: TokenClaims = Claims,
                          service=Depends(deps.get_distribution_service)) -> DataResponse[AutoAssignSettings]:
    """Managers: hand tickets over at shift end and share unclaimed ones out (every minute)."""
    enabled = await service.set_enabled(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id,
                                        enabled=request.enabled)
    return DataResponse(data=AutoAssignSettings(enabled=enabled))


@router.post("/organizations/{org_id}/staff/auto-assign/run", response_model=DataResponse[list[MoveResponse]])
async def run_auto_assign(org_id: str, claims: TokenClaims = Claims,
                          service=Depends(deps.get_distribution_service)) -> DataResponse[list[MoveResponse]]:
    """Managers: do a pass now instead of waiting for the next minute."""
    moves = await service.run_now(org_id=_org(org_id, claims), actor_user_id=claims.subject_user_id)
    return DataResponse(data=[MoveResponse(ticket_id=m.ticket_id, ticket_number=m.ticket_number, kind=m.kind,
                                           from_user_id=m.from_user_id, to_user_id=m.to_user_id) for m in moves])

