"""Staff shifts (a weekly schedule) and leave requests.

A shift is a weekly slot for one member: weekday (0 = Monday ... 6 = Sunday) and a start
and end time ("HH:MM", end after start, same day). A leave request covers whole days
(start to end, inclusive, at most 60 days), is approved or rejected by a manager other
than the requester, and can be cancelled by its requester while pending or before it starts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from enum import StrEnum

from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError, EntityNotFoundError
from app.platform_core.shared_kernel.error_codes import ErrorCode
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow

_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MAX_LEAVE_DAYS = 60


class InvalidStaffingError(BusinessRuleViolationError):
    def __init__(self, message: str) -> None:
        super().__init__("staffing_invalid", message)


class StaffingForbiddenError(BusinessRuleViolationError):
    code = ErrorCode.FORBIDDEN

    def __init__(self, message: str) -> None:
        super().__init__("staffing_forbidden", message)


class ShiftNotFoundError(EntityNotFoundError):
    def __init__(self, shift_id: object) -> None:
        super().__init__("Shift", shift_id)


class LeaveRequestNotFoundError(EntityNotFoundError):
    def __init__(self, leave_id: object) -> None:
        super().__init__("LeaveRequest", leave_id)


def _minutes(value: str) -> int:
    match = _TIME.match(value or "")
    if not match:
        raise InvalidStaffingError("Times must look like 09:00 or 17:30")
    return int(match.group(1)) * 60 + int(match.group(2))


@dataclass
class Shift:
    id: EntityId
    org_id: OrgId
    user_id: UserId
    weekday: int
    start_time: str
    end_time: str
    created_by_user_id: UserId
    created_at: datetime
    # The clock the times are written in (an IANA name such as Africa/Cairo): the time zone of
    # whoever entered the shift. Every viewer (web, bot) then agrees on when it runs.
    timezone: str = "UTC"

    @classmethod
    def create(cls, *, org_id: OrgId, user_id: UserId, weekday: int, start_time: str, end_time: str,
               created_by_user_id: UserId, timezone: str = "UTC") -> "Shift":
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise InvalidStaffingError("Unknown time zone") from exc
        if weekday not in range(7):
            raise InvalidStaffingError("The weekday must be 0 (Monday) to 6 (Sunday)")
        if _minutes(end_time) <= _minutes(start_time):
            raise InvalidStaffingError("A shift must end after it starts, on the same day")
        return cls(id=EntityId(new_uuid7()), org_id=org_id, user_id=user_id, weekday=weekday, start_time=start_time,
                   end_time=end_time, created_by_user_id=created_by_user_id, created_at=utcnow(), timezone=timezone)

    def local(self, moment: datetime) -> datetime:
        """`moment` (timezone-aware) on this shift's own clock."""
        return moment.astimezone(ZoneInfo(self.timezone))

    def covers(self, moment: datetime) -> bool:
        """True if `moment` (any timezone-aware instant) falls inside this shift, on its own clock."""
        moment = self.local(moment)
        minute = moment.hour * 60 + moment.minute
        return moment.weekday() == self.weekday and _minutes(self.start_time) <= minute < _minutes(self.end_time)


class LeaveStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


@dataclass
class LeaveRequest:
    id: EntityId
    org_id: OrgId
    user_id: UserId
    start_date: date
    end_date: date
    reason: str
    status: LeaveStatus
    created_at: datetime
    decided_by_user_id: UserId | None = None
    decided_at: datetime | None = None

    @classmethod
    def create(cls, *, org_id: OrgId, user_id: UserId, start_date: date, end_date: date, reason: str,
               today: date) -> "LeaveRequest":
        if end_date < start_date:
            raise InvalidStaffingError("Leave must end on or after its first day")
        if start_date < today:
            raise InvalidStaffingError("Leave cannot start in the past")
        if (end_date - start_date).days + 1 > MAX_LEAVE_DAYS:
            raise InvalidStaffingError(f"One request can cover at most {MAX_LEAVE_DAYS} days")
        text = (reason or "").strip()
        if len(text) > 500:
            raise InvalidStaffingError("The reason can have at most 500 characters")
        return cls(id=EntityId(new_uuid7()), org_id=org_id, user_id=user_id, start_date=start_date,
                   end_date=end_date, reason=text, status=LeaveStatus.PENDING, created_at=utcnow())

    def decide(self, *, approved: bool, actor_user_id: UserId) -> None:
        if actor_user_id == self.user_id:
            raise StaffingForbiddenError("You cannot decide your own leave request")
        if self.status != LeaveStatus.PENDING:
            raise InvalidStaffingError("Only a pending request can be approved or rejected")
        self.status = LeaveStatus.APPROVED if approved else LeaveStatus.REJECTED
        self.decided_by_user_id, self.decided_at = actor_user_id, utcnow()

    def cancel(self, *, actor_user_id: UserId, today: date) -> None:
        if actor_user_id != self.user_id:
            raise StaffingForbiddenError("Only the requester can cancel a leave request")
        if self.status == LeaveStatus.PENDING or (self.status == LeaveStatus.APPROVED and self.start_date > today):
            self.status = LeaveStatus.CANCELLED
            return
        raise InvalidStaffingError("Only a pending request, or approved leave that has not started, can be cancelled")

    def covers(self, day: date) -> bool:
        return self.status == LeaveStatus.APPROVED and self.start_date <= day <= self.end_date
