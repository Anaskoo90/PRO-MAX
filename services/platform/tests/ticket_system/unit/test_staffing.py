"""Shifts and leave: rules, who is on now (time zones, leave), permissions."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.ticket_system.application.staffing import StaffingService
from app.ticket_system.domain.exceptions import InsufficientTicketPermissionError
from app.ticket_system.domain.staffing import InvalidStaffingError, LeaveRequest, Shift, StaffingForbiddenError
from tests.ticket_system.unit.fakes import FakeTicketUnitOfWork
from tests.ticket_system.unit.test_commissions import Checker


class FakeStaffing:
    def __init__(self) -> None:
        self.shifts, self.leave = {}, {}

    async def list_shifts(self, org_id):
        return sorted((s for s in self.shifts.values() if s.org_id == org_id), key=lambda s: (s.weekday, s.start_time))

    async def get_shift(self, shift_id):
        return self.shifts.get(shift_id)

    async def add_shift(self, s) -> None:
        self.shifts[s.id] = s

    async def delete_shift(self, shift_id) -> None:
        self.shifts.pop(shift_id, None)

    async def list_leave(self, org_id, *, user_id=None):
        return [l for l in self.leave.values() if l.org_id == org_id and (user_id is None or l.user_id == user_id)]

    async def get_leave(self, leave_id):
        return self.leave.get(leave_id)

    async def add_leave(self, l) -> None:
        self.leave[l.id] = l

    async def update_leave(self, l) -> None:
        self.leave[l.id] = l


def _shift(weekday=0, start="09:00", end="17:00"):
    return Shift.create(org_id=OrgId(new_uuid7()), user_id=UserId(new_uuid7()), weekday=weekday, start_time=start,
                        end_time=end, created_by_user_id=UserId(new_uuid7()))


@pytest.mark.parametrize(("weekday", "start", "end"), [(7, "09:00", "10:00"), (0, "10:00", "09:00"), (0, "09:00", "09:00"),
                                                      (0, "9:00", "10:00"), (0, "24:00", "23:00")])
def test_invalid_shifts_are_refused(weekday, start, end) -> None:
    with pytest.raises(InvalidStaffingError):
        _shift(weekday, start, end)


def test_shift_covers_its_own_weekday_and_hours_only() -> None:
    shift = _shift(0, "09:00", "17:00")  # Monday
    assert shift.covers(datetime(2026, 12, 14, 9, 0, tzinfo=UTC))  # a Monday
    assert not shift.covers(datetime(2026, 12, 14, 17, 0, tzinfo=UTC))  # end is exclusive
    assert not shift.covers(datetime(2026, 12, 15, 10, 0, tzinfo=UTC))  # Tuesday


def test_a_shift_runs_on_its_own_clock_whatever_the_viewer() -> None:
    cairo = Shift.create(org_id=OrgId(new_uuid7()), user_id=UserId(new_uuid7()), weekday=0, start_time="22:00",
                         end_time="23:30", created_by_user_id=UserId(new_uuid7()), timezone="Africa/Cairo")
    # Monday 22:30 in Cairo is Monday 20:30 UTC; 22:30 UTC is already Tuesday in Cairo.
    assert cairo.covers(datetime(2026, 12, 14, 20, 30, tzinfo=UTC))
    assert not cairo.covers(datetime(2026, 12, 14, 22, 30, tzinfo=UTC))
    with pytest.raises(InvalidStaffingError):
        Shift.create(org_id=OrgId(new_uuid7()), user_id=UserId(new_uuid7()), weekday=0, start_time="09:00",
                     end_time="10:00", created_by_user_id=UserId(new_uuid7()), timezone="Mars/Base")


def test_leave_rules() -> None:
    org, user, boss = OrgId(new_uuid7()), UserId(new_uuid7()), UserId(new_uuid7())
    today = date(2026, 12, 12)
    with pytest.raises(InvalidStaffingError):
        LeaveRequest.create(org_id=org, user_id=user, start_date=today - timedelta(days=1), end_date=today, reason="", today=today)
    with pytest.raises(InvalidStaffingError):
        LeaveRequest.create(org_id=org, user_id=user, start_date=today, end_date=today + timedelta(days=60), reason="", today=today)
    leave = LeaveRequest.create(org_id=org, user_id=user, start_date=today, end_date=today, reason="", today=today)
    with pytest.raises(StaffingForbiddenError):
        leave.decide(approved=True, actor_user_id=user)  # not your own
    leave.decide(approved=True, actor_user_id=boss)
    with pytest.raises(InvalidStaffingError):
        leave.decide(approved=False, actor_user_id=boss)  # already decided
    with pytest.raises(InvalidStaffingError):
        leave.cancel(actor_user_id=user, today=today)  # approved and already started


@pytest.fixture
def world():
    uow = FakeTicketUnitOfWork()
    uow.staffing = FakeStaffing()
    org, boss, mate = OrgId(new_uuid7()), UserId(new_uuid7()), UserId(new_uuid7())
    return dict(uow=uow, org=org, boss=boss, mate=mate,
                service=StaffingService(uow_factory=lambda: uow, permission_checker=Checker({boss})))


@pytest.mark.asyncio
async def test_on_now_uses_the_time_zone_and_skips_people_on_leave(world) -> None:
    s, org, boss, mate = world["service"], world["org"], world["boss"], world["mate"]
    await s.add_shift(org_id=org, actor_user_id=boss, user_id=mate, weekday=0, start_time="09:00", end_time="17:00",
                      timezone="Africa/Cairo")
    monday_10_cairo = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)  # 10:00 in Cairo (UTC+2)
    assert len(await s.on_now(org_id=org, actor_user_id=mate, tz="Africa/Cairo", now=monday_10_cairo)) == 1
    # the viewer's own zone no longer changes the answer: the shift is on Cairo's clock
    assert len(await s.on_now(org_id=org, actor_user_id=mate, tz="UTC", now=monday_10_cairo)) == 1
    assert await s.on_now(org_id=org, actor_user_id=mate, tz="UTC", now=datetime(2026, 12, 14, 6, 0, tzinfo=UTC)) == []
    leave = LeaveRequest.create(org_id=org, user_id=mate, start_date=date(2026, 12, 14), end_date=date(2026, 12, 14),
                                reason="", today=date(2026, 12, 12))
    leave.decide(approved=True, actor_user_id=boss)
    await world["uow"].staffing.add_leave(leave)
    assert await s.on_now(org_id=org, actor_user_id=mate, tz="Africa/Cairo", now=monday_10_cairo) == []
    with pytest.raises(InvalidStaffingError):
        await s.on_now(org_id=org, actor_user_id=mate, tz="Mars/Base", now=monday_10_cairo)


@pytest.mark.asyncio
async def test_managers_edit_shifts_and_decide_members_see_their_own_leave(world) -> None:
    s, org, boss, mate = world["service"], world["org"], world["boss"], world["mate"]
    with pytest.raises(InsufficientTicketPermissionError):
        await s.add_shift(org_id=org, actor_user_id=mate, user_id=mate, weekday=1, start_time="09:00", end_time="10:00")
    await s.add_shift(org_id=org, actor_user_id=boss, user_id=mate, weekday=1, start_time="09:00", end_time="12:00")
    with pytest.raises(InvalidStaffingError):  # overlapping shift for the same member
        await s.add_shift(org_id=org, actor_user_id=boss, user_id=mate, weekday=1, start_time="11:00", end_time="13:00")
    leave = await s.request_leave(org_id=org, actor_user_id=mate, start_date=date.today() + timedelta(days=5),
                                  end_date=date.today() + timedelta(days=6), reason="Exams")
    other = UserId(new_uuid7())
    await s.request_leave(org_id=org, actor_user_id=other, start_date=date.today() + timedelta(days=5),
                          end_date=date.today() + timedelta(days=5), reason="")
    assert [l.user_id for l in await s.list_leave(org_id=org, actor_user_id=mate)] == [mate]
    assert len(await s.list_leave(org_id=org, actor_user_id=boss)) == 2
    with pytest.raises(InsufficientTicketPermissionError):
        await s.decide_leave(org_id=org, actor_user_id=mate, leave_id=leave.id, approved=True)
    decided = await s.decide_leave(org_id=org, actor_user_id=boss, leave_id=leave.id, approved=True)
    assert decided.status.value == "approved"
    cancelled = await s.cancel_leave(org_id=org, actor_user_id=mate, leave_id=leave.id)  # approved, not started
    assert cancelled.status.value == "cancelled"


class Guilds:
    def __init__(self, mapping) -> None:
        self.mapping = mapping

    async def resolve_org_id(self, *, discord_guild_id):
        return self.mapping.get(discord_guild_id)


class Names:
    def __init__(self, names) -> None:
        self.names = names  # (org, user) -> name

    async def display_name(self, *, org_id, user_id):
        return self.names.get((org_id, user_id))


@pytest.mark.asyncio
async def test_bot_sees_who_is_on_now_by_discord_server_with_names_only(world) -> None:
    from app.ticket_system.domain.exceptions import GuildNotLinkedForTicketsError

    org, boss, mate, uow = world["org"], world["boss"], world["mate"], world["uow"]
    gone = UserId(new_uuid7())
    s = StaffingService(uow_factory=lambda: uow, permission_checker=Checker({boss}),
                        guild_resolver=Guilds({"g1": org}), member_names=Names({(org, mate): "Mo", (org, boss): "Olivia"}))
    cairo = {"timezone": "Africa/Cairo"}
    await s.add_shift(org_id=org, actor_user_id=boss, user_id=mate, weekday=0, start_time="09:00", end_time="17:00", **cairo)
    await s.add_shift(org_id=org, actor_user_id=boss, user_id=boss, weekday=0, start_time="08:00", end_time="12:00", **cairo)
    await s.add_shift(org_id=org, actor_user_id=boss, user_id=gone, weekday=0, start_time="08:00", end_time="18:00", **cairo)
    other_org = OrgId(new_uuid7())
    await uow.staffing.add_shift(Shift.create(org_id=other_org, user_id=UserId(new_uuid7()), weekday=0,
                                              start_time="00:00", end_time="23:59", created_by_user_id=boss))
    monday_10_cairo = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)

    entries = await s.on_now_for_guild(discord_guild_id="g1", tz="Africa/Cairo", now=monday_10_cairo)
    # ends soonest first; a removed member (no name) and another organization's shift are left out
    assert [(e.display_name, e.start_time, e.end_time, e.timezone) for e in entries] == [
        ("Olivia", "08:00", "12:00", "Africa/Cairo"), ("Mo", "09:00", "17:00", "Africa/Cairo")]

    leave = LeaveRequest.create(org_id=org, user_id=mate, start_date=date(2026, 12, 14), end_date=date(2026, 12, 14),
                                reason="", today=date(2026, 12, 12))
    leave.decide(approved=True, actor_user_id=boss)
    await uow.staffing.add_leave(leave)
    entries = await s.on_now_for_guild(discord_guild_id="g1", tz="Africa/Cairo", now=monday_10_cairo)
    assert [e.display_name for e in entries] == ["Olivia"]

    with pytest.raises(GuildNotLinkedForTicketsError):
        await s.on_now_for_guild(discord_guild_id="unknown", tz="UTC")
    with pytest.raises(InvalidStaffingError):
        await s.on_now_for_guild(discord_guild_id="g1", tz="Mars/Base")
