"""
In-memory fakes satisfying the Identity repository Protocols
(app.identity.domain.repositories) — used to unit-test application-layer
services (RBAC Engine, etc.) without a real database, since the Protocols
are structural and any object with matching methods satisfies them.
"""

from __future__ import annotations

from app.identity.domain.entities import Session, User
from app.identity.domain.organization import Organization
from app.identity.domain.rbac import Permission, Role, UserRoleAssignment
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId


class FakeUserRepository:
    def __init__(self) -> None:
        self.users: dict[EntityId, User] = {}

    async def get_by_id(self, user_id: EntityId) -> User | None:
        return self.users.get(user_id)

    async def get_by_id_for_share(self, user_id: EntityId) -> User | None:
        return await self.get_by_id(user_id)

    async def get_by_id_for_update(self, user_id: EntityId) -> User | None:
        return await self.get_by_id(user_id)

    async def get_by_email(self, org_id: OrgId, email: str) -> User | None:
        return next((u for u in self.users.values() if u.org_id == org_id and str(u.email) == email), None)

    async def list_by_org(self, org_id: OrgId, *, offset: int = 0, limit: int = 50) -> list[User]:
        matches = [u for u in self.users.values() if u.org_id == org_id]
        return matches[offset : offset + limit]

    async def search(
        self, org_id: OrgId, *, query: str | None = None, status: str | None = None, sort=None,
        offset: int = 0, limit: int = 50,
    ):
        matches = [u for u in self.users.values() if u.org_id == org_id]
        if status is not None:
            matches = [u for u in matches if u.status.value == status]
        if query:
            needle = query.lower()
            matches = [
                u for u in matches
                if needle in u.display_name.lower() or needle in str(u.email).lower()
            ]

        for sort_field in reversed(sort or []):
            matches.sort(key=lambda u: getattr(u, sort_field.field), reverse=sort_field.descending)
        if not sort:
            matches.sort(key=lambda u: u.display_name)

        total = len(matches)
        return matches[offset : offset + limit], total

    async def add(self, user: User) -> None:
        self.users[user.id] = user

    async def update(self, user: User) -> None:
        self.users[user.id] = user


class FakeOrganizationRepository:
    def __init__(self) -> None:
        self.organizations: dict[EntityId, Organization] = {}
        # org ids passed to get_by_id_for_update, in call order — lets unit
        # tests assert which operations take the organization row lock.
        self.locked_org_ids: list[EntityId] = []
        # ...and to get_by_id_for_share (authentication's shared lock).
        self.shared_org_ids: list[EntityId] = []

    async def get_by_id(self, org_id: EntityId) -> Organization | None:
        return self.organizations.get(org_id)

    async def get_by_id_for_update(self, org_id: EntityId) -> Organization | None:
        self.locked_org_ids.append(org_id)
        return self.organizations.get(org_id)

    async def get_by_id_for_share(self, org_id: EntityId) -> Organization | None:
        self.shared_org_ids.append(org_id)
        return self.organizations.get(org_id)

    async def get_by_slug(self, slug: str) -> Organization | None:
        return next((o for o in self.organizations.values() if o.slug == slug), None)

    async def add(self, organization: Organization) -> None:
        self.organizations[organization.id] = organization

    async def update(self, organization: Organization) -> None:
        self.organizations[organization.id] = organization


class FakeSessionRepository:
    def __init__(self) -> None:
        self.sessions: dict[EntityId, Session] = {}
        self.locked_families: list[EntityId] = []
        # set by FakeUnitOfWork: user id -> that user's org id (the real
        # repository joins on the users table)
        self.org_of_user = lambda _user_id: None

    async def get_by_id(self, session_id: EntityId) -> Session | None:
        return self.sessions.get(session_id)

    async def get_by_refresh_token_hash(self, refresh_token_hash: str) -> Session | None:
        return next((s for s in self.sessions.values() if s.refresh_token_hash == refresh_token_hash), None)

    async def list_active_for_user(self, user_id: EntityId) -> list[Session]:
        return [s for s in self.sessions.values() if s.user_id == user_id and s.is_active()]

    async def revoke_all_for_org(self, org_id: EntityId) -> int:
        revoked = 0
        for session in self.sessions.values():
            if session.is_active() and self.org_of_user(session.user_id) == org_id:
                session.revoke()
                revoked += 1
        return revoked

    async def claim_for_rotation(self, refresh_token_hash: str) -> Session | None:
        # Mirrors the SQL: a single check-and-set on the live, unexpired session owning the token.
        session = await self.get_by_refresh_token_hash(refresh_token_hash)
        if session is None or not session.is_active():
            return None
        session.rotate()
        return session

    async def revoke_family(self, family_id: EntityId) -> int:
        revoked = 0
        for session in self.sessions.values():
            if session.family_id == family_id and session.revoked_at is None:
                session.revoke()
                revoked += 1
        return revoked

    async def lock_family(self, family_id: EntityId) -> None:
        self.locked_families.append(family_id)

    async def revoke_all_for_user_except_family(self, user_id: EntityId, keep_family_id) -> int:
        revoked = 0
        for session in self.sessions.values():
            if (
                session.user_id == user_id
                and session.revoked_at is None
                and session.family_id != keep_family_id
            ):
                session.revoke()
                revoked += 1
        return revoked

    async def revoke_all_for_user(self, user_id: EntityId) -> int:
        revoked = 0
        for session in self.sessions.values():
            if session.user_id == user_id and session.revoked_at is None:
                session.revoke()
                revoked += 1
        return revoked

    async def add(self, session: Session) -> None:
        self.sessions[session.id] = session

    async def update(self, session: Session) -> None:
        self.sessions[session.id] = session


class FakeAuditRecordSink:
    def __init__(self) -> None:
        self.records: list = []

    async def write(self, record) -> None:
        self.records.append(record)


class FakeRoleRepository:
    def __init__(self) -> None:
        self.roles: dict[EntityId, Role] = {}

    async def get_by_id(self, role_id: EntityId) -> Role | None:
        return self.roles.get(role_id)

    async def get_by_name(self, org_id: OrgId | None, name: str) -> Role | None:
        return next((r for r in self.roles.values() if r.org_id == org_id and r.name == name), None)

    async def list_system_roles(self) -> list[Role]:
        return [r for r in self.roles.values() if r.is_system_role]

    async def list_for_org(self, org_id: OrgId) -> list[Role]:
        return [r for r in self.roles.values() if r.org_id == org_id]

    async def add(self, role: Role) -> None:
        self.roles[role.id] = role

    async def update(self, role: Role) -> None:
        self.roles[role.id] = role

    async def delete(self, role_id: EntityId) -> None:
        self.roles.pop(role_id, None)


class FakePermissionRepository:
    def __init__(self) -> None:
        self.permissions: dict[EntityId, Permission] = {}

    async def get_by_id(self, permission_id: EntityId) -> Permission | None:
        return self.permissions.get(permission_id)

    async def get_by_key(self, resource: str, action: str) -> Permission | None:
        return next((p for p in self.permissions.values() if p.resource == resource and p.action == action), None)

    async def list_all(self) -> list[Permission]:
        return list(self.permissions.values())

    async def add(self, permission: Permission) -> None:
        self.permissions[permission.id] = permission


class FakeUserRoleAssignmentRepository:
    def __init__(self) -> None:
        self.assignments: list[UserRoleAssignment] = []

    async def list_for_user(self, user_id: UserId, org_id: OrgId) -> list[UserRoleAssignment]:
        return [a for a in self.assignments if a.user_id == user_id and a.org_id == org_id]

    async def get(self, user_id: UserId, role_id: EntityId) -> UserRoleAssignment | None:
        return next((a for a in self.assignments if a.user_id == user_id and a.role_id == role_id), None)

    async def add(self, assignment: UserRoleAssignment) -> None:
        self.assignments.append(assignment)

    async def delete(self, assignment_id: EntityId) -> None:
        self.assignments = [a for a in self.assignments if a.id != assignment_id]


class FakeAuditLogRepository:
    def __init__(self) -> None:
        self.records: list = []

    async def add(self, record) -> None:
        self.records.append(record)

    async def list_for_org(self, org_id, *, category=None, limit: int = 50):
        results = [r for r in self.records if r.org_id == org_id]
        if category is not None:
            results = [r for r in results if r.category == category]
        return results[:limit]


class FakeOutboxWriter:
    def __init__(self) -> None:
        self.events: list = []

    async def append(self, event) -> None:
        self.events.append(event)


class FakeOrganizationInvitationRepository:
    """Only what RoleService needs (role-in-use check); invitation flows are
    covered end-to-end against the real database."""

    def __init__(self) -> None:
        self.referenced_role_ids: set[EntityId] = set()

    async def exists_for_role(self, role_id: EntityId) -> bool:
        return role_id in self.referenced_role_ids


class FakeUnitOfWork:
    """Satisfies IdentityUnitOfWorkPort for the repositories a given test
    actually exercises; unused attributes are left None deliberately, so a
    test that touches one accidentally gets a clear AttributeError rather
    than silently succeeding against an empty fake."""

    def __init__(
        self, *, users=None, organizations=None, sessions=None, roles=None, permissions=None,
        user_role_assignments=None, audit_logs=None,
    ) -> None:
        self.users = users or FakeUserRepository()
        self.organizations = organizations or FakeOrganizationRepository()
        self.sessions = sessions or FakeSessionRepository()
        self.sessions.org_of_user = lambda user_id: (
            u.org_id if (u := self.users.users.get(user_id)) is not None else None
        )
        self.roles = roles or FakeRoleRepository()
        self.permissions = permissions or FakePermissionRepository()
        self.user_role_assignments = user_role_assignments or FakeUserRoleAssignmentRepository()
        self.audit_logs = audit_logs or FakeAuditLogRepository()
        self.organization_invitations = FakeOrganizationInvitationRepository()
        self.outbox = FakeOutboxWriter()

    async def flush(self) -> None:
        return None

    async def __aenter__(self) -> "FakeUnitOfWork":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None
