"""Shifts and leave. Everyone who can read tickets sees the schedule and who is on now;
managers (organization:update) edit shifts and decide leave; members request their own
leave and see only their own requests."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow
from app.ticket_system.application.authorization_helpers import TicketAuthorization
from app.ticket_system.application.ports import OrgPermissionCheckerPort
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError
from app.ticket_system.domain.staffing import (
    InvalidStaffingError,
    LeaveRequest,
    LeaveRequestNotFoundError,
    Shift,
    ShiftNotFoundError,
)


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidStaffingError("Unknown time zone") from exc


class StaffingService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort) -> None:
        self._uow_factory = uow_factory
        self._checker = permission_checker
        self._tickets = TicketAuthorization(permission_checker=permission_checker)

    async def _manager(self, org_id, user_id) -> bool:
        return await self._checker.has_permission(user_id=user_id, org_id=org_id, resource="organization", action="update")

    async def _assert_manager(self, org_id, user_id) -> None:
        if not await self._manager(org_id, user_id):
            raise InsufficientTicketPermissionError("organization:update")

    async def _audit(self, uow, org_id, actor, action, resource_id, metadata=None) -> None:
        await uow.audit_logs.add(TicketAuditLogRecord.create(
            org_id=org_id, category=TicketAuditEventCategory.TICKET_CHANGE, action=action, actor_user_id=actor,
            resource_type="staffing", resource_id=str(resource_id), metadata=metadata or {},
        ))

    async def list_shifts(self, *, org_id: OrgId, actor_user_id: UserId) -> list[Shift]:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            return await uow.staffing.list_shifts(org_id)

    async def add_shift(self, *, org_id: OrgId, actor_user_id: UserId, user_id: UUID, weekday: int,
                        start_time: str, end_time: str) -> Shift:
        await self._assert_manager(org_id, actor_user_id)
        if not await self._checker.has_permission(user_id=user_id, org_id=org_id, resource="ticket", action="read"):
            raise InvalidStaffingError("Shifts can only be given to active members of this organization")
        shift = Shift.create(org_id=org_id, user_id=user_id, weekday=weekday, start_time=start_time,
                             end_time=end_time, created_by_user_id=actor_user_id)
        async with self._uow_factory() as uow:
            for other in await uow.staffing.list_shifts(org_id):
                if other.user_id == user_id and other.weekday == weekday and not (
                    shift.end_time <= other.start_time or shift.start_time >= other.end_time
                ):
                    raise InvalidStaffingError("This member already has a shift at that time")
            await uow.staffing.add_shift(shift)
            await self._audit(uow, org_id, actor_user_id, "shift_added", shift.id,
                              {"user_id": str(user_id), "weekday": weekday, "start": start_time, "end": end_time})
            await uow.commit()
        return shift

    async def delete_shift(self, *, org_id: OrgId, actor_user_id: UserId, shift_id: UUID) -> None:
        await self._assert_manager(org_id, actor_user_id)
        async with self._uow_factory() as uow:
            shift = await uow.staffing.get_shift(shift_id)
            if shift is None or shift.org_id != org_id:
                raise ShiftNotFoundError(shift_id)
            await uow.staffing.delete_shift(shift_id)
            await self._audit(uow, org_id, actor_user_id, "shift_removed", shift_id)
            await uow.commit()

    async def on_now(self, *, org_id: OrgId, actor_user_id: UserId, tz: str | None, now: datetime | None = None) -> list[Shift]:
        """Shifts running now in time zone `tz`, without people on approved leave today."""
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        local = (now or utcnow()).astimezone(zone(tz))
        async with self._uow_factory() as uow:
            shifts = [s for s in await uow.staffing.list_shifts(org_id) if s.covers(local)]
            away = {l.user_id for l in await uow.staffing.list_leave(org_id) if l.covers(local.date())}
        return [s for s in shifts if s.user_id not in away]

    async def list_leave(self, *, org_id: OrgId, actor_user_id: UserId) -> list[LeaveRequest]:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        manager = await self._manager(org_id, actor_user_id)
        async with self._uow_factory() as uow:
            return await uow.staffing.list_leave(org_id, user_id=None if manager else actor_user_id)

    async def request_leave(self, *, org_id: OrgId, actor_user_id: UserId, start_date: date, end_date: date,
                            reason: str, tz: str | None = None) -> LeaveRequest:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        leave = LeaveRequest.create(org_id=org_id, user_id=actor_user_id, start_date=start_date, end_date=end_date,
                                    reason=reason, today=utcnow().astimezone(zone(tz)).date())
        async with self._uow_factory() as uow:
            await uow.staffing.add_leave(leave)
            await self._audit(uow, org_id, actor_user_id, "leave_requested", leave.id,
                              {"start": start_date.isoformat(), "end": end_date.isoformat()})
            await uow.commit()
        return leave

    async def _load_leave(self, uow, org_id, leave_id) -> LeaveRequest:
        leave = await uow.staffing.get_leave(leave_id)
        if leave is None or leave.org_id != org_id:
            raise LeaveRequestNotFoundError(leave_id)
        return leave

    async def decide_leave(self, *, org_id: OrgId, actor_user_id: UserId, leave_id: UUID, approved: bool) -> LeaveRequest:
        await self._assert_manager(org_id, actor_user_id)
        async with self._uow_factory() as uow:
            leave = await self._load_leave(uow, org_id, leave_id)
            leave.decide(approved=approved, actor_user_id=actor_user_id)
            await uow.staffing.update_leave(leave)
            await self._audit(uow, org_id, actor_user_id, "leave_approved" if approved else "leave_rejected", leave_id)
            await uow.commit()
        return leave

    async def cancel_leave(self, *, org_id: OrgId, actor_user_id: UserId, leave_id: UUID, tz: str | None = None) -> LeaveRequest:
        await self._tickets.assert_permission(org_id=org_id, user_id=actor_user_id, action="read")
        async with self._uow_factory() as uow:
            leave = await self._load_leave(uow, org_id, leave_id)
            leave.cancel(actor_user_id=actor_user_id, today=utcnow().astimezone(zone(tz)).date())
            await uow.staffing.update_leave(leave)
            await self._audit(uow, org_id, actor_user_id, "leave_cancelled", leave_id)
            await uow.commit()
        return leave
