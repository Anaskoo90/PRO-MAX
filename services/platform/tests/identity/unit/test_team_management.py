import pytest
from app.identity.application.team_management import TeamService
from app.identity.domain.entities import User
from app.identity.domain.exceptions import TeamNotFoundError, UserNotFoundError
from app.identity.domain.team import Team, TeamMembership, TeamRole
from app.identity.domain.value_objects import Email
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from tests.identity.unit.fakes import FakeOutboxWriter


class _Teams:
    def __init__(self, team: Team) -> None:
        self.team = team

    async def get_by_id(self, team_id: EntityId) -> Team | None:
        return self.team if team_id == self.team.id else None

    async def update(self, team: Team) -> None:
        self.team = team


class _Memberships:
    def __init__(self, membership: TeamMembership) -> None:
        self.membership = membership
        self.deleted = False

    async def get(self, team_id: EntityId, user_id: UserId) -> TeamMembership | None:
        if not self.deleted and (team_id, user_id) == (self.membership.team_id, self.membership.user_id):
            return self.membership
        return None

    async def add(self, membership: TeamMembership) -> None:
        self.membership = membership

    async def update(self, membership: TeamMembership) -> None:
        self.membership = membership

    async def delete(self, membership_id: EntityId) -> None:
        assert membership_id == self.membership.id
        self.deleted = True


class _Users:
    def __init__(self, user: User | None = None) -> None:
        self.user = user

    async def get_by_id(self, user_id: EntityId) -> User | None:
        return self.user if self.user is not None and self.user.id == user_id else None


class _AuditLogs:
    def __init__(self) -> None:
        self.records: list = []

    async def add(self, record) -> None:
        self.records.append(record)


class _UnitOfWork:
    def __init__(
        self, team: Team, membership: TeamMembership, user: User | None = None
    ) -> None:
        self.teams = _Teams(team)
        self.team_memberships = _Memberships(membership)
        self.users = _Users(user)
        self.outbox = FakeOutboxWriter()
        self.audit_logs = _AuditLogs()

    async def __aenter__(self) -> "_UnitOfWork":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def commit(self) -> None:
        return None


@pytest.mark.asyncio
async def test_org_a_cannot_modify_org_b_team_or_its_memberships() -> None:
    org_a = OrgId(new_uuid7())
    org_b = OrgId(new_uuid7())
    team_b = Team.create(org_id=org_b, name="Organization B Team")
    member_b = TeamMembership.create(team_id=team_b.id, user_id=UserId(new_uuid7()))
    uow = _UnitOfWork(team_b, member_b)
    service = TeamService(uow_factory=lambda: uow, dispatcher=EventDispatcher())

    with pytest.raises(TeamNotFoundError):
        await service.update_team(org_id=org_a, team_id=team_b.id, name="Compromised", description=None)
    with pytest.raises(TeamNotFoundError):
        await service.delete_team(org_id=org_a, team_id=team_b.id)
    with pytest.raises(TeamNotFoundError):
        await service.add_member(org_id=org_a, team_id=team_b.id, user_id=UserId(new_uuid7()))
    with pytest.raises(TeamNotFoundError):
        await service.update_member_role(
            org_id=org_a, team_id=team_b.id, user_id=member_b.user_id, team_role=TeamRole.LEAD
        )
    with pytest.raises(TeamNotFoundError):
        await service.remove_member(org_id=org_a, team_id=team_b.id, user_id=member_b.user_id)

    assert team_b.name == "Organization B Team"
    assert team_b.is_deleted is False
    assert member_b.team_role is TeamRole.MEMBER
    assert uow.team_memberships.deleted is False


@pytest.mark.asyncio
async def test_org_a_cannot_list_org_b_team_memberships() -> None:
    org_a = OrgId(new_uuid7())
    team_b = Team.create(org_id=OrgId(new_uuid7()), name="Organization B Team")
    member_b = TeamMembership.create(team_id=team_b.id, user_id=UserId(new_uuid7()))
    service = TeamService(uow_factory=lambda: _UnitOfWork(team_b, member_b), dispatcher=EventDispatcher())

    with pytest.raises(TeamNotFoundError):
        await service.list_members_for_org(org_id=org_a, team_id=team_b.id)


@pytest.mark.asyncio
async def test_team_cannot_add_a_user_owned_by_another_org() -> None:
    org_a = OrgId(new_uuid7())
    org_b = OrgId(new_uuid7())
    team_a = Team.create(org_id=org_a, name="Organization A Team")
    user_b = User.register(
        org_id=org_b,
        email=Email("foreign-member@example.com"),
        password_hash="hash",
        display_name="Foreign Member",
    )
    placeholder_membership = TeamMembership.create(
        team_id=team_a.id, user_id=UserId(new_uuid7())
    )
    uow = _UnitOfWork(team_a, placeholder_membership, user_b)
    service = TeamService(uow_factory=lambda: uow, dispatcher=EventDispatcher())

    with pytest.raises(UserNotFoundError):
        await service.add_member(
            org_id=org_a,
            team_id=team_a.id,
            user_id=UserId(user_b.id),
        )

    assert uow.team_memberships.membership == placeholder_membership


@pytest.mark.asyncio
async def test_same_tenant_team_membership_publishes_durable_events() -> None:
    org_id = OrgId(new_uuid7())
    team = Team.create(org_id=org_id, name="Support")
    user = User.register(
        org_id=org_id,
        email=Email("support-member@example.com"),
        password_hash="hash",
        display_name="Support Member",
    )
    placeholder = TeamMembership.create(
        team_id=team.id, user_id=UserId(new_uuid7())
    )
    uow = _UnitOfWork(team, placeholder, user)
    service = TeamService(uow_factory=lambda: uow, dispatcher=EventDispatcher())

    membership = await service.add_member(
        org_id=org_id, team_id=team.id, user_id=UserId(user.id)
    )
    await service.remove_member(
        org_id=org_id, team_id=team.id, user_id=UserId(user.id)
    )

    assert membership.user_id == user.id
    assert [event.payload["event_type"] for event in uow.outbox.events] == [
        "identity.team_member_added",
        "identity.team_member_removed",
    ]
    assert {event.org_id for event in uow.outbox.events} == {org_id}
