"""Teams submodule: create, update, delete, membership, roles, hierarchy."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.identity.application import audit_events
from app.identity.domain.audit import AuditEventCategory
from app.identity.domain.events import TeamMemberAdded, TeamMemberRemoved
from app.identity.domain.exceptions import (
    TeamHierarchyCycleError,
    TeamMembershipNotFoundError,
    TeamNotFoundError,
    UserNotFoundError,
)
from app.identity.domain.team import Team, TeamMembership, TeamRole
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.events.integration_event import append_domain_events_to_outbox
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId


@dataclass(frozen=True, slots=True)
class TeamDTO:
    id: UUID
    org_id: UUID
    name: str
    description: str
    parent_team_id: UUID | None


@dataclass(frozen=True, slots=True)
class TeamMembershipDTO:
    id: UUID
    team_id: UUID
    user_id: UUID
    team_role: str


def _to_dto(team: Team) -> TeamDTO:
    return TeamDTO(id=team.id, org_id=team.org_id, name=team.name, description=team.description, parent_team_id=team.parent_team_id)


def _membership_to_dto(m: TeamMembership) -> TeamMembershipDTO:
    return TeamMembershipDTO(id=m.id, team_id=m.team_id, user_id=m.user_id, team_role=m.team_role.value)


class TeamService:
    def __init__(self, *, uow_factory, dispatcher: EventDispatcher) -> None:
        self._uow_factory = uow_factory
        self._dispatcher = dispatcher

    async def create_team(
        self,
        *,
        org_id: OrgId,
        name: str,
        description: str = "",
        parent_team_id: EntityId | None = None,
        actor_user_id: UserId | None = None,
    ) -> TeamDTO:
        async with self._uow_factory() as uow:
            if parent_team_id is not None:
                await self._get_team_for_org(uow, team_id=parent_team_id, org_id=org_id)
            team = Team.create(org_id=org_id, name=name, description=description, parent_team_id=parent_team_id)
            await uow.teams.add(team)
            await audit_events.record(
                uow, org_id=team.org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_created", actor_user_id=actor_user_id, resource_type="team",
                resource_id=team.id,
                metadata={
                    "name": name,
                    "parent_team_id": str(parent_team_id) if parent_team_id else None,
                },
            )
            events = team.pull_domain_events()
            await append_domain_events_to_outbox(uow.outbox, events, org_id=team.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(team)

    async def update_team(
        self,
        *,
        org_id: OrgId,
        team_id: EntityId,
        name: str | None,
        description: str | None,
        actor_user_id: UserId | None = None,
    ) -> TeamDTO:
        async with self._uow_factory() as uow:
            team = await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)
            team.update(name=name, description=description)
            await uow.teams.update(team)
            await audit_events.record(
                uow, org_id=team.org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_updated", actor_user_id=actor_user_id, resource_type="team",
                resource_id=team.id,
                metadata={
                    "name_changed": name is not None,
                    "description_changed": description is not None,
                },
            )
            events = team.pull_domain_events()
            await append_domain_events_to_outbox(uow.outbox, events, org_id=team.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(team)

    async def set_parent(
        self,
        *,
        org_id: OrgId,
        team_id: EntityId,
        parent_team_id: EntityId | None,
        actor_user_id: UserId | None = None,
    ) -> TeamDTO:
        async with self._uow_factory() as uow:
            team = await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)

            if parent_team_id is not None:
                if parent_team_id == team_id:
                    raise TeamHierarchyCycleError()
                await self._get_team_for_org(uow, team_id=parent_team_id, org_id=org_id)
                teams_by_id: dict[EntityId, Team] = {}
                cursor: EntityId | None = parent_team_id
                while cursor is not None:
                    if cursor == team_id:
                        raise TeamHierarchyCycleError()
                    ancestor = teams_by_id.get(cursor) or await uow.teams.get_by_id(cursor)
                    if ancestor is None:
                        break
                    teams_by_id[cursor] = ancestor
                    cursor = ancestor.parent_team_id

            team.set_parent(parent_team_id)
            await uow.teams.update(team)
            await audit_events.record(
                uow, org_id=team.org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_parent_changed", actor_user_id=actor_user_id, resource_type="team",
                resource_id=team.id,
                metadata={
                    "parent_team_id": str(parent_team_id) if parent_team_id else None
                },
            )
            events = team.pull_domain_events()
            await append_domain_events_to_outbox(uow.outbox, events, org_id=team.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(team)

    async def delete_team(
        self,
        *,
        org_id: OrgId,
        team_id: EntityId,
        actor_user_id: UserId | None = None,
    ) -> None:
        async with self._uow_factory() as uow:
            team = await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)
            team.delete()
            await uow.teams.update(team)
            await audit_events.record(
                uow, org_id=team.org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_deleted", actor_user_id=actor_user_id, resource_type="team",
                resource_id=team.id,
            )
            events = team.pull_domain_events()
            await append_domain_events_to_outbox(uow.outbox, events, org_id=team.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)

    async def add_member(
        self,
        *,
        org_id: OrgId,
        team_id: EntityId,
        user_id: UserId,
        team_role: TeamRole = TeamRole.MEMBER,
        actor_user_id: UserId | None = None,
    ) -> TeamMembershipDTO:
        async with self._uow_factory() as uow:
            team = await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)
            user = await uow.users.get_by_id(EntityId(user_id))
            if user is None or user.org_id != org_id:
                raise UserNotFoundError(user_id)
            existing = await uow.team_memberships.get(team_id, user_id)
            if existing is not None:
                return _membership_to_dto(existing)
            membership = TeamMembership.create(team_id=team_id, user_id=user_id, team_role=team_role)
            await uow.team_memberships.add(membership)
            await audit_events.record(
                uow, org_id=team.org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_member_added", actor_user_id=actor_user_id, resource_type="team",
                resource_id=team.id,
                metadata={"user_id": str(user_id), "team_role": team_role.value},
            )
            event = TeamMemberAdded(
                aggregate_id=team.id,
                user_id=user_id,
                team_role=team_role.value,
            )
            await append_domain_events_to_outbox(uow.outbox, [event], org_id=team.org_id)
            await uow.commit()
            await self._dispatcher.dispatch(event)
            return _membership_to_dto(membership)

    async def update_member_role(
        self,
        *,
        org_id: OrgId,
        team_id: EntityId,
        user_id: UserId,
        team_role: TeamRole,
        actor_user_id: UserId | None = None,
    ) -> TeamMembershipDTO:
        async with self._uow_factory() as uow:
            await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)
            membership = await uow.team_memberships.get(team_id, user_id)
            if membership is None:
                raise TeamMembershipNotFoundError(team_id, user_id)
            previous_role = membership.team_role
            membership.team_role = team_role
            await uow.team_memberships.update(membership)
            await audit_events.record(
                uow, org_id=org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_member_role_changed", actor_user_id=actor_user_id,
                resource_type="team", resource_id=team_id,
                metadata={
                    "user_id": str(user_id),
                    "from": getattr(previous_role, "value", str(previous_role)),
                    "to": team_role.value,
                },
            )
            await uow.commit()
            return _membership_to_dto(membership)

    async def remove_member(
        self,
        *,
        org_id: OrgId,
        team_id: EntityId,
        user_id: UserId,
        actor_user_id: UserId | None = None,
    ) -> None:
        async with self._uow_factory() as uow:
            team = await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)
            membership = await uow.team_memberships.get(team_id, user_id)
            if membership is None:
                raise TeamMembershipNotFoundError(team_id, user_id)
            await uow.team_memberships.delete(membership.id)
            await audit_events.record(
                uow, org_id=team.org_id, category=AuditEventCategory.TEAM_CHANGE,
                action="team_member_removed", actor_user_id=actor_user_id, resource_type="team",
                resource_id=team.id,
                metadata={"user_id": str(user_id)},
            )
            event = TeamMemberRemoved(aggregate_id=team.id, user_id=user_id)
            await append_domain_events_to_outbox(uow.outbox, [event], org_id=team.org_id)
            await uow.commit()
            await self._dispatcher.dispatch(event)

    async def list_members(self, *, team_id: EntityId) -> list[TeamMembershipDTO]:
        async with self._uow_factory() as uow:
            memberships = await uow.team_memberships.list_for_team(team_id)
            return [_membership_to_dto(m) for m in memberships]

    async def list_members_for_org(self, *, org_id: OrgId, team_id: EntityId) -> list[TeamMembershipDTO]:
        async with self._uow_factory() as uow:
            await self._get_team_for_org(uow, team_id=team_id, org_id=org_id)
            memberships = await uow.team_memberships.list_for_team(team_id)
            return [_membership_to_dto(m) for m in memberships]

    async def list_teams_for_org(self, *, org_id: OrgId) -> list[TeamDTO]:
        async with self._uow_factory() as uow:
            teams = await uow.teams.list_for_org(org_id)
            return [_to_dto(t) for t in teams]

    @staticmethod
    async def _get_team_for_org(uow, *, team_id: EntityId, org_id: OrgId) -> Team:
        team = await uow.teams.get_by_id(team_id)
        if team is None or team.org_id != org_id:
            raise TeamNotFoundError(team_id)
        return team
