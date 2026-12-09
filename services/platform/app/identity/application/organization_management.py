"""
Organization Management submodule: create, update, settings, ownership,
members, status.

`register_organization_with_owner` is the platform's actual bootstrap
entry point — resolves the chicken-and-egg between Organization (needs an
owner_user_id up front) and User.register() (needs an org_id up front, and
must be used rather than the raw constructor so it records UserRegistered)
by pre-generating a placeholder owner id to construct the Organization,
then pointing it at the User's real generated id once User.register() has
run, all within one transaction rather than a two-request flow. This is
also the only supported way to create an organization; every other member
joins through OrganizationInvitationService's token-backed acceptance flow.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.identity.application.dtos import UserProfileDTO, user_to_profile_dto
from app.identity.application.security import RegistrationLimiter
from app.identity.domain.audit import AuditEventCategory, AuditLogRecord
from app.identity.domain.entities import PasswordHistoryEntry, User, UserStatus
from app.identity.domain.exceptions import (
    InvalidOwnershipTransferTargetError,
    NotOrganizationOwnerError,
    OrganizationNotFoundError,
    OrganizationSlugTakenError,
    OwnerRoleNotConfiguredError,
    UserNotFoundError,
    WeakPasswordError,
)
from app.identity.domain.organization import Organization
from app.identity.domain.rbac import UserRoleAssignment
from app.identity.domain.value_objects import Email
from app.platform_core.api.sorting import SortField
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.events.integration_event import append_domain_events_to_outbox
from app.platform_core.security.hashing import PasswordHashingService
from app.platform_core.security.password_policy import DEFAULT_PASSWORD_POLICY, PasswordPolicy
from app.platform_core.shared_kernel.dtos import PagedResult
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7


@dataclass(frozen=True, slots=True)
class OrganizationDTO:
    id: UUID
    name: str
    slug: str
    owner_user_id: UUID
    status: str
    settings: dict[str, Any]
    description: str | None
    logo_url: str | None


def _to_dto(org: Organization) -> OrganizationDTO:
    return OrganizationDTO(
        id=org.id, name=org.name, slug=org.slug, owner_user_id=org.owner_user_id, status=org.status.value,
        settings=org.settings, description=org.description, logo_url=org.logo_url,
    )


class OrganizationManagementService:
    def __init__(
        self,
        *,
        uow_factory,
        password_hasher: PasswordHashingService,
        dispatcher: EventDispatcher,
        password_policy: PasswordPolicy = DEFAULT_PASSWORD_POLICY,
        owner_system_role_name: str = "org_owner",
        registration_limiter: RegistrationLimiter | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._password_hasher = password_hasher
        self._dispatcher = dispatcher
        self._password_policy = password_policy
        self._owner_system_role_name = owner_system_role_name
        self._registration_limiter = registration_limiter

    async def register_organization_with_owner(
        self,
        *,
        org_name: str,
        slug: str,
        owner_email: str,
        owner_password: str,
        owner_display_name: str,
        ip_address: str | None = None,
    ) -> tuple[OrganizationDTO, UUID]:
        # First, before any validation or database work (see RegistrationLimiter).
        if self._registration_limiter is not None:
            await self._registration_limiter.check(
                owner_email=owner_email, ip_address=ip_address or "unknown"
            )
        violations = self._password_policy.violations(owner_password)
        if violations:
            raise WeakPasswordError(violations)

        async with self._uow_factory() as uow:
            if await uow.organizations.get_by_slug(slug) is not None:
                raise OrganizationSlugTakenError(slug)

            # Fail safely before anything is created: an organization whose
            # owner never receives the owner role is permanently unmanageable
            # (nobody could ever hold organization:manage_ownership), so a
            # missing/unseeded owner role aborts the whole registration.
            owner_role = await uow.roles.get_by_name(None, self._owner_system_role_name)
            if owner_role is None:
                raise OwnerRoleNotConfiguredError(self._owner_system_role_name)

            # The organization records its owner's id at creation, so the id
            # is chosen first and handed to User.register — the owner's real
            # id is therefore correct from the start, including in the
            # OrganizationCreated event (no placeholder, no later fix-up).
            owner_user_id = UserId(new_uuid7())
            org = Organization.create(name=org_name, slug=slug, owner_user_id=owner_user_id)

            password_hash = self._password_hasher.hash(owner_password)
            owner = User.register(
                org_id=OrgId(org.id), email=Email(owner_email), password_hash=password_hash,
                display_name=owner_display_name, user_id=owner_user_id,
            )

            # Flushed between each dependent add: org/user/password_history/
            # user_role_assignments have real FK chains (users.org_id ->
            # organizations.id, password_history.user_id -> users.id), but
            # the ORM models have no relationship() between them by design
            # (see identity/infrastructure/orm_models.py), so SQLAlchemy
            # won't auto-order these INSERTs within a single flush.
            await uow.organizations.add(org)
            await uow.flush()
            await uow.users.add(owner)
            await uow.flush()
            await uow.password_history.add(PasswordHistoryEntry.create(user_id=owner.id, password_hash=password_hash))

            await uow.user_role_assignments.add(
                UserRoleAssignment.create(user_id=owner.id, role_id=owner_role.id, org_id=OrgId(org.id))
            )

            events = org.pull_domain_events() + owner.pull_domain_events()
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=org.id, category=AuditEventCategory.ORGANIZATION_CHANGE, action="organization_created",
                    actor_user_id=owner.id, resource_type="organization", resource_id=str(org.id),
                )
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=OrgId(org.id),
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(org), owner.id

    async def get(self, *, org_id: EntityId) -> OrganizationDTO:
        async with self._uow_factory() as uow:
            org = await uow.organizations.get_by_id(org_id)
            if org is None:
                raise OrganizationNotFoundError(org_id)
            return _to_dto(org)

    async def update(
        self, *, org_id: EntityId, name: str | None, actor_user_id: UUID,
        slug: str | None = None, description: str | None = None, logo_url: str | None = None,
    ) -> OrganizationDTO:
        async with self._uow_factory() as uow:
            org = await uow.organizations.get_by_id(org_id)
            if org is None:
                raise OrganizationNotFoundError(org_id)

            changed_fields: list[str] = []
            if name is not None:
                org.rename(name)
                changed_fields.append("name")
            if slug is not None and slug != org.slug:
                existing = await uow.organizations.get_by_slug(slug)
                if existing is not None and existing.id != org.id:
                    raise OrganizationSlugTakenError(slug)
                org.change_slug(slug)
                changed_fields.append("slug")
            if description is not None:
                org.update_description(description)
                changed_fields.append("description")
            if logo_url is not None:
                org.update_logo_url(logo_url)
                changed_fields.append("logo_url")

            await uow.organizations.update(org)
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=org.id, category=AuditEventCategory.ORGANIZATION_CHANGE, action="organization_updated",
                    actor_user_id=actor_user_id, resource_type="organization", resource_id=str(org.id),
                    metadata={"changed_fields": changed_fields},
                )
            )
            await uow.commit()
            return _to_dto(org)

    async def update_settings(self, *, org_id: EntityId, patch: dict[str, Any], actor_user_id: UUID) -> OrganizationDTO:
        async with self._uow_factory() as uow:
            org = await uow.organizations.get_by_id(org_id)
            if org is None:
                raise OrganizationNotFoundError(org_id)
            org.update_settings(patch)
            await uow.organizations.update(org)
            events = org.pull_domain_events()
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=org.id, category=AuditEventCategory.ORGANIZATION_CHANGE, action="organization_settings_updated",
                    actor_user_id=actor_user_id, resource_type="organization", resource_id=str(org.id),
                    metadata={"changed_keys": list(patch.keys())},
                )
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=OrgId(org.id),
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(org)

    async def transfer_ownership(self, *, org_id: EntityId, new_owner_user_id: UUID, actor_user_id: UUID) -> OrganizationDTO:
        async with self._uow_factory() as uow:
            # Lock order: the organization row first (see
            # SqlAlchemyOrganizationRepository.get_by_id_for_update). Holding
            # it serializes this transfer against other transfers, user
            # suspension/deactivation and owner-role revocation, so every
            # check below runs against state no concurrent transaction can
            # change until we commit.
            org = await uow.organizations.get_by_id_for_update(org_id)
            if org is None:
                raise OrganizationNotFoundError(org_id)
            # Only the *designated* owner can hand ownership over. Holding the
            # org_owner role is not enough: co-owners and former owners hold
            # it too and must not be able to take the organization.
            if org.owner_user_id != actor_user_id:
                raise NotOrganizationOwnerError()
            new_owner = await uow.users.get_by_id(EntityId(new_owner_user_id))
            if new_owner is None or new_owner.org_id != org.id:
                raise UserNotFoundError(new_owner_user_id)
            if new_owner.id == org.owner_user_id:
                raise InvalidOwnershipTransferTargetError("already_owner")
            if new_owner.status != UserStatus.ACTIVE:
                raise InvalidOwnershipTransferTargetError("not_active")
            owner_role = await uow.roles.get_by_name(None, self._owner_system_role_name)
            if owner_role is None:
                raise OwnerRoleNotConfiguredError(self._owner_system_role_name)

            previous_owner_user_id = org.owner_user_id
            org.transfer_ownership(UserId(new_owner_user_id))
            await uow.organizations.update(org)

            if await uow.user_role_assignments.get(UserId(new_owner_user_id), owner_role.id) is None:
                await uow.user_role_assignments.add(
                    UserRoleAssignment.create(user_id=UserId(new_owner_user_id), role_id=owner_role.id, org_id=OrgId(org.id))
                )
            # Same transaction: the previous owner stops being an owner at the
            # moment the new one starts. Only the owner role is removed; any
            # other roles they hold are left exactly as they were.
            previous_assignment = await uow.user_role_assignments.get(previous_owner_user_id, owner_role.id)
            if previous_assignment is not None:
                await uow.user_role_assignments.delete(previous_assignment.id)

            events = org.pull_domain_events()
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=org.id, category=AuditEventCategory.ORGANIZATION_CHANGE, action="ownership_transferred",
                    actor_user_id=actor_user_id, resource_type="organization", resource_id=str(org.id),
                    metadata={
                        "new_owner_user_id": str(new_owner_user_id),
                        "previous_owner_user_id": str(previous_owner_user_id),
                    },
                )
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=OrgId(org.id),
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(org)

    async def list_members(self, *, org_id: OrgId, offset: int = 0, limit: int = 50):
        async with self._uow_factory() as uow:
            return await uow.users.list_by_org(org_id, offset=offset, limit=limit)

    async def search_members(
        self, *, org_id: OrgId, query: str | None = None, status: str | None = None,
        sort: list[SortField] | None = None, page: int = 1, page_size: int = 50,
    ) -> PagedResult[UserProfileDTO]:
        """The dashboard's member-listing endpoint — same data as
        list_members, plus free-text search, a status filter, sort, and a
        real total count for pagination UI (list_members has none of
        those; kept as-is rather than folded into this, same reasoning as
        Ticket System's list_for_org/search_for_org split in Phase 2A)."""
        async with self._uow_factory() as uow:
            users, total = await uow.users.search(
                org_id, query=query, status=status, sort=sort, offset=(page - 1) * page_size, limit=page_size,
            )
            return PagedResult(items=[user_to_profile_dto(u) for u in users], total=total, page=page, page_size=page_size)

    async def get_member(self, *, org_id: OrgId, user_id: EntityId) -> UserProfileDTO:
        """Member-detail lookup, scoped to the requesting admin's own org —
        a member id that resolves to a *different* org's user is treated
        as not-found rather than 403, so this endpoint never confirms or
        denies another organization's user IDs exist."""
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
            if user is None or user.org_id != org_id:
                raise UserNotFoundError(user_id)
            return user_to_profile_dto(user)

    async def _set_status(
        self, *, org_id: EntityId, action: str, transition, actor_user_id: UUID, revoke_sessions: bool = False
    ) -> OrganizationDTO:
        async with self._uow_factory() as uow:
            # Organization row first (FOR UPDATE), the same lock order as
            # ownership transfer and user suspension. Authentication takes the
            # matching FOR SHARE before issuing a session, so a login/refresh
            # either finished before this lock was granted (its session is
            # revoked below) or waits and then sees the new status.
            org = await uow.organizations.get_by_id_for_update(org_id)
            if org is None:
                raise OrganizationNotFoundError(org_id)
            transition(org)
            await uow.organizations.update(org)
            events = org.pull_domain_events()
            # Suspending/deactivating must also end sessions that already
            # exist; reactivation deliberately does not resurrect them (users
            # log in again).
            revoked_sessions = await uow.sessions.revoke_all_for_org(org.id) if revoke_sessions else None
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=org.id, category=AuditEventCategory.ORGANIZATION_CHANGE, action=action,
                    actor_user_id=actor_user_id, resource_type="organization", resource_id=str(org.id),
                    metadata=None if revoked_sessions is None else {"revoked_sessions": revoked_sessions},
                )
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=OrgId(org.id),
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            return _to_dto(org)

    async def suspend(self, *, org_id: EntityId, actor_user_id: UUID) -> OrganizationDTO:
        return await self._set_status(org_id=org_id, action="organization_suspended", transition=Organization.suspend, actor_user_id=actor_user_id, revoke_sessions=True)

    async def reactivate(self, *, org_id: EntityId, actor_user_id: UUID) -> OrganizationDTO:
        return await self._set_status(org_id=org_id, action="organization_reactivated", transition=Organization.reactivate, actor_user_id=actor_user_id)

    async def deactivate(self, *, org_id: EntityId, actor_user_id: UUID) -> OrganizationDTO:
        return await self._set_status(org_id=org_id, action="organization_deactivated", transition=Organization.deactivate, actor_user_id=actor_user_id, revoke_sessions=True)
