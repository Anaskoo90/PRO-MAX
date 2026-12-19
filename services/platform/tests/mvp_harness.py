"""Helpers for MVP HTTP tests built on tests.http_harness.

`grant_and_login` gives a harness tenant's member an organization-scoped role holding exactly the
named permissions and signs them in. Permission rows that do not exist yet are created and
removed again by `cleanup`; role_permissions rows (no org_id, so the harness cleanup cannot see
them) are removed there too. Everything else lives under the tenant's organization and is removed
by the harness itself.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.identity.domain.entities import User
from app.identity.domain.rbac import Permission, Role, UserRoleAssignment
from app.identity.domain.value_objects import Email
from app.platform_core.security.hashing import PasswordHashingService
from app.platform_core.shared_kernel.types import OrgId
from app.ticket_system.domain.entities import Ticket
from app.ticket_system.domain.value_objects import TicketActor
from app.ticket_system.infrastructure.unit_of_work import TicketUnitOfWork
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.http_harness import PASSWORD


@dataclass
class Grants:
    http_env: object
    role_ids: list = field(default_factory=list)
    permission_ids: list = field(default_factory=list)

    async def grant_and_login(self, tenant, permissions: list[tuple[str, str]], *, user=None, email=None) -> dict:
        """Signs in `user` (default: the tenant's member) holding exactly `permissions`; returns
        the auth headers."""
        user = user or tenant.user
        email = email or tenant.email
        role = Role.create_custom_role(org_id=tenant.org_id, name=f"qa-{uuid.uuid4().hex[:8]}")
        async with self.http_env.make_uow() as uow:
            for resource, action in permissions:
                permission = await uow.permissions.get_by_key(resource, action)
                if permission is None:
                    permission = Permission.create(resource=resource, action=action, description="test-only")
                    await uow.permissions.add(permission)
                    self.permission_ids.append(permission.id)
                role.grant_permission(permission.id)
            await uow.roles.add(role)
            await uow.user_role_assignments.add(
                UserRoleAssignment.create(user_id=user.id, role_id=role.id, org_id=tenant.org_id)
            )
            await uow.commit()
        self.role_ids.append(role.id)
        response = await self.http_env.client.post(
            "/api/v1/auth/login", json={"org_slug": tenant.slug, "email": email, "password": PASSWORD}
        )
        assert response.status_code == 200, response.text
        return self.http_env.bearer(response.json())

    async def add_member(self, tenant, tag: str = "member"):
        """A second verified, active member in the tenant's organization: (user, email)."""
        email = f"{tag}-{uuid.uuid4().hex[:10]}@example.com"
        user = User.register(
            org_id=tenant.org_id, email=Email(email), password_hash=PasswordHashingService().hash(PASSWORD),
            display_name=tag,
        )
        user.verify_email()
        async with self.http_env.make_uow() as uow:
            await uow.users.add(user)
            await uow.commit()
        return user, email

    async def cleanup(self) -> None:
        async with self.http_env.make_uow() as uow:
            for role_id in self.role_ids:
                await uow.session.execute(
                    text("DELETE FROM identity.role_permissions WHERE role_id = :r"), {"r": role_id}
                )
            for permission_id in self.permission_ids:
                await uow.session.execute(
                    text("DELETE FROM identity.role_permissions WHERE permission_id = :p"), {"p": permission_id}
                )
                await uow.session.execute(text("DELETE FROM identity.permissions WHERE id = :p"), {"p": permission_id})
            await uow.commit()


async def make_ticket(
    database_url: str, org_id: OrgId, *, title: str = "QA ticket", guild_id: str | None = None,
    channel_id: str | None = None, opener_discord_user_id: str = "900000000000000001",
) -> Ticket:
    """A ticket stored directly in `org_id` (removed with the organization by the harness)."""
    engine = create_async_engine(database_url)
    try:
        async with TicketUnitOfWork(async_sessionmaker(engine, expire_on_commit=False)) as uow:
            number = await uow.tickets.next_ticket_number(org_id)
            ticket = Ticket.create(
                org_id=org_id, discord_guild_id=guild_id or f"g-{uuid.uuid4().hex[:12]}", ticket_number=number,
                discord_channel_id=channel_id or f"{uuid.uuid4().int % 10**18:018d}", title=title,
                opener=TicketActor(discord_user_id=opener_discord_user_id),
            )
            await uow.tickets.add(ticket)
            await uow.commit()
            return ticket
    finally:
        await engine.dispose()


async def link_guild(database_url: str, org_id: OrgId, linked_by_user_id, *, guild_id: str | None = None) -> str:
    """An ACTIVE Discord guild link for `org_id`; returns the Discord guild ID."""
    from app.discord_integration.domain.entities import GuildLink
    from app.discord_integration.infrastructure.unit_of_work import DiscordIntegrationUnitOfWork

    guild_id = guild_id or f"{uuid.uuid4().int % 10**18:018d}"
    engine = create_async_engine(database_url)
    try:
        async with DiscordIntegrationUnitOfWork(async_sessionmaker(engine, expire_on_commit=False)) as uow:
            await uow.guild_links.add(
                GuildLink.create(
                    org_id=org_id, discord_guild_id=guild_id, discord_guild_name="QA test server",
                    linked_by_user_id=linked_by_user_id,
                )
            )
            await uow.commit()
        return guild_id
    finally:
        await engine.dispose()


async def make_category(database_url: str, org_id: OrgId, guild_id: str, name: str = "Billing"):
    from app.ticket_system.domain.entities import TicketCategory

    engine = create_async_engine(database_url)
    try:
        async with TicketUnitOfWork(async_sessionmaker(engine, expire_on_commit=False)) as uow:
            category = TicketCategory.create(
                org_id=org_id, discord_guild_id=guild_id, name=name,
                discord_category_channel_id=f"{uuid.uuid4().int % 10**18:018d}", staff_discord_role_ids=[],
            )
            await uow.ticket_categories.add(category)
            await uow.commit()
            return category
    finally:
        await engine.dispose()
