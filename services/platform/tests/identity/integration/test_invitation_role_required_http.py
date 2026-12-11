# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness (see that module's docstring).
"""POST /organizations/{org_id}/invitations over real HTTP: the role is never implied.

The web form used to preselect the first role the API listed (org_owner). The backend must
not have an equivalent default: an invitation without an explicit, valid role is refused with
422 before anything is stored or emailed, even for a member authorized to invite. An explicit
role is stored exactly as requested.

The inviter holds an organization-scoped role with only organization:invite_member. Nothing
global is seeded (other integration tests rely on there being no system roles), and the rows
this module adds outside the tenant's organization are removed afterwards.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from app.identity.domain.rbac import Permission, Role, UserRoleAssignment
from app.main import identity_module
from sqlalchemy import text

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _Mail:
    def __init__(self) -> None:
        self.messages = []

    async def send(self, message) -> None:
        self.messages.append(message)


@pytest_asyncio.fixture(loop_scope="session")
async def inviter(http_env):
    """A tenant whose only member holds an org-scoped role with organization:invite_member,
    signed in over HTTP. Yields (tenant, auth headers)."""
    tenant = await http_env.create_tenant("invrole")
    created_permission_id = None
    role = Role.create_custom_role(org_id=tenant.org_id, name=f"inviter-{uuid.uuid4().hex[:8]}")
    async with http_env.make_uow() as uow:
        permission = await uow.permissions.get_by_key("organization", "invite_member")
        if permission is None:
            permission = Permission.create(
                resource="organization", action="invite_member", description="test-only"
            )
            await uow.permissions.add(permission)
            created_permission_id = permission.id
        role.grant_permission(permission.id)
        await uow.roles.add(role)
        await uow.user_role_assignments.add(
            UserRoleAssignment.create(user_id=tenant.user.id, role_id=role.id, org_id=tenant.org_id)
        )
        await uow.commit()
    try:
        tokens = await http_env.login_ok(tenant)
        yield tenant, http_env.bearer(tokens)
    finally:
        # role_permissions has no org_id, so the harness cleanup cannot remove it.
        async with http_env.make_uow() as uow:
            await uow.session.execute(
                text("DELETE FROM identity.role_permissions WHERE role_id = :r"), {"r": role.id}
            )
            if created_permission_id is not None:
                await uow.session.execute(
                    text("DELETE FROM identity.permissions WHERE id = :p"),
                    {"p": created_permission_id},
                )
            await uow.commit()


async def _pending(http_env, tenant) -> int:
    async with http_env.make_uow() as uow:
        return len(await uow.organization_invitations.list_pending_for_org(tenant.org_id))


@pytest.mark.parametrize(
    "role_field",
    [{}, {"role_id": None}, {"role_id": ""}],
    ids=["role_id omitted", "role_id null", "role_id empty"],
)
async def test_an_invitation_without_a_role_is_refused_and_nothing_is_created(
    http_env, inviter, monkeypatch, role_field: dict
) -> None:
    mail = _Mail()
    monkeypatch.setattr(identity_module.notification_dispatcher, "_email_provider", mail)
    tenant, headers = inviter

    response = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/invitations",
        json={"email": f"qa-{uuid.uuid4().hex[:10]}@example.com", **role_field},
        headers=headers,
    )

    assert response.status_code == 422, response.text
    assert await _pending(http_env, tenant) == 0  # no invitation, so no role granted by default
    assert mail.messages == []  # and no invitation email


async def test_an_explicit_role_is_stored_exactly_as_requested(
    http_env, inviter, monkeypatch
) -> None:
    monkeypatch.setattr(identity_module.notification_dispatcher, "_email_provider", _Mail())
    tenant, headers = inviter
    role = Role.create_custom_role(org_id=tenant.org_id, name=f"invitee-{uuid.uuid4().hex[:8]}")
    async with http_env.make_uow() as uow:
        await uow.roles.add(role)
        await uow.commit()

    response = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/invitations",
        json={"email": f"qa-{uuid.uuid4().hex[:10]}@example.com", "role_id": str(role.id)},
        headers=headers,
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["role_id"] == str(role.id)
    assert await _pending(http_env, tenant) == 1
