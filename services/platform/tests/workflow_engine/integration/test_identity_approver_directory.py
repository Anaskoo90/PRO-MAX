"""The real Identity-backed approver directory (real PostgreSQL): only the organization's
own active users are listed, so suspended, deactivated, unverified and deleted users - and
users of other organizations - can never make an approval request look decidable."""

# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import pytest
from app.identity.domain.entities import User
from app.identity.domain.value_objects import Email
from app.main import identity_module
from app.platform_core.shared_kernel.utils import utcnow
from app.workflow_engine.infrastructure.identity_approver_directory import (
    IdentityApproverDirectoryAdapter,
)
from sqlalchemy import text

from tests.http_harness import http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _add_user(env, org_id, tag: str) -> User:
    user = User.register(
        org_id=org_id,
        email=Email(f"{tag}-{org_id.hex[:8]}@example.com"),
        password_hash="x",
        display_name=tag,
    )
    async with env.make_uow() as uow:
        await uow.users.add(user)
        await uow.commit()
    return user


async def _set(env, user_id, **columns) -> None:
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    async with env.make_uow() as uow:
        await uow.session.execute(
            text(f"UPDATE identity.users SET {assignments} WHERE id = :id"),
            {**columns, "id": user_id},
        )
        await uow.commit()


async def test_lists_only_this_organizations_active_users(http_env) -> None:
    tenant = await http_env.create_tenant("approvers")
    other = await http_env.create_tenant("approvers-other")
    active = await _add_user(http_env, tenant.org_id, "active")
    await _set(http_env, active.id, status="active")
    unverified = await _add_user(http_env, tenant.org_id, "unverified")  # pending_verification
    suspended = await _add_user(http_env, tenant.org_id, "suspended")
    await _set(http_env, suspended.id, status="suspended")
    deactivated = await _add_user(http_env, tenant.org_id, "deactivated")
    await _set(http_env, deactivated.id, status="deactivated")
    deleted = await _add_user(http_env, tenant.org_id, "deleted")
    await _set(http_env, deleted.id, status="active", deleted_at=utcnow())

    directory = IdentityApproverDirectoryAdapter(identity_module.create_unit_of_work)
    listed = await directory.list_active_user_ids(org_id=tenant.org_id, offset=0, limit=200)

    assert set(listed) == {tenant.user.id, active.id}
    assert other.user.id not in listed and unverified.id not in listed


async def test_pages_cover_every_active_user_once_even_after_inactive_ones(http_env) -> None:
    """Regression guard: a page must never come back empty just because the users on it were
    inactive, or the search for an approver would stop early and wrongly refuse."""
    tenant = await http_env.create_tenant("approver-pages")
    for index in range(4):  # created before the active ones: would fill the first pages
        await _add_user(http_env, tenant.org_id, f"inactive{index}")
    extra = []
    for index in range(5):
        user = await _add_user(http_env, tenant.org_id, f"p{index}")
        await _set(http_env, user.id, status="active")
        extra.append(user.id)
    directory = IdentityApproverDirectoryAdapter(identity_module.create_unit_of_work)

    seen, offset = [], 0
    while page := await directory.list_active_user_ids(
        org_id=tenant.org_id, offset=offset, limit=2
    ):
        seen.extend(page)
        offset += 2
    assert sorted(seen) == sorted([tenant.user.id, *extra])
