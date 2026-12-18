"""SQLAlchemy-backed implementations of the Discord Integration repository Protocols."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.discord_integration.domain.audit import DiscordAuditEventCategory, DiscordAuditLogRecord
from app.discord_integration.domain.entities import GuildLink, GuildSetupToken
from app.discord_integration.infrastructure import mappers
from app.discord_integration.infrastructure.orm_models import (
    DiscordAuditLogOrmModel,
    GuildLinkOrmModel,
    GuildSetupTokenOrmModel,
)
from app.platform_core.persistence.optimistic_lock import claim_version
from app.platform_core.shared_kernel.types import EntityId, OrgId
from app.platform_core.shared_kernel.utils import utcnow


class SqlAlchemyGuildSetupTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_token_hash(self, token_hash: str) -> GuildSetupToken | None:
        stmt = select(GuildSetupTokenOrmModel).where(GuildSetupTokenOrmModel.token_hash == token_hash)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.guild_setup_token_to_domain(row) if row else None

    async def add(self, token: GuildSetupToken) -> None:
        self._session.add(mappers.guild_setup_token_to_orm(token))

    async def consume(self, token_id: EntityId, *, discord_guild_id: str) -> datetime | None:
        """Atomically consume the setup code for one guild (conditional UPDATE holding the
        row lock): a code can link exactly one guild, however many requests race for it."""
        now = utcnow()
        stmt = (
            update(GuildSetupTokenOrmModel)
            .where(
                GuildSetupTokenOrmModel.id == token_id,
                GuildSetupTokenOrmModel.consumed_at.is_(None),
                GuildSetupTokenOrmModel.expires_at > now,
            )
            .values(consumed_at=now, consumed_by_discord_guild_id=discord_guild_id)
            .returning(GuildSetupTokenOrmModel.consumed_at)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def update(self, token: GuildSetupToken) -> None:
        row = await self._session.get(GuildSetupTokenOrmModel, token.id)
        if row is None:
            raise ValueError(f"GuildSetupToken {token.id} not found for update")
        mappers.guild_setup_token_to_orm(token, row)

    async def invalidate_outstanding_for_org(self, org_id: OrgId) -> None:
        stmt = (
            update(GuildSetupTokenOrmModel)
            .where(GuildSetupTokenOrmModel.org_id == org_id, GuildSetupTokenOrmModel.consumed_at.is_(None))
            .values(consumed_at=utcnow())
        )
        await self._session.execute(stmt)


class SqlAlchemyGuildLinkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, guild_link_id: EntityId) -> GuildLink | None:
        row = await self._session.get(GuildLinkOrmModel, guild_link_id)
        return mappers.guild_link_to_domain(row) if row else None

    async def get_by_discord_guild_id(self, discord_guild_id: str) -> GuildLink | None:
        stmt = select(GuildLinkOrmModel).where(GuildLinkOrmModel.discord_guild_id == discord_guild_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.guild_link_to_domain(row) if row else None

    async def get_active_by_discord_guild_id(self, discord_guild_id: str) -> GuildLink | None:
        stmt = select(GuildLinkOrmModel).where(
            GuildLinkOrmModel.discord_guild_id == discord_guild_id, GuildLinkOrmModel.status == "active"
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.guild_link_to_domain(row) if row else None

    async def list_for_org(self, org_id: OrgId) -> list[GuildLink]:
        stmt = select(GuildLinkOrmModel).where(GuildLinkOrmModel.org_id == org_id)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.guild_link_to_domain(r) for r in rows]

    async def add(self, link: GuildLink) -> None:
        self._session.add(mappers.guild_link_to_orm(link))

    async def update(self, link: GuildLink) -> None:
        row = await claim_version(
            self._session, GuildLinkOrmModel, link.id, link.version, entity_name="GuildLink"
        )
        mappers.guild_link_to_orm(link, row)
        row.version = link.version + 1
        link.version += 1


class SqlAlchemyDiscordAuditLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, record: DiscordAuditLogRecord) -> None:
        self._session.add(mappers.audit_log_to_orm(record))

    async def list_for_org(
        self, org_id: OrgId, *, category: DiscordAuditEventCategory | None = None, limit: int = 50
    ) -> list[DiscordAuditLogRecord]:
        stmt = select(DiscordAuditLogOrmModel).where(DiscordAuditLogOrmModel.org_id == org_id)
        if category is not None:
            stmt = stmt.where(DiscordAuditLogOrmModel.category == category.value)
        stmt = stmt.order_by(DiscordAuditLogOrmModel.occurred_at.desc()).limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.audit_log_to_domain(r) for r in rows]


class SqlAlchemyMemberLinkRepository:
    """Discord account <-> GuildDesk member links, and the one-time codes that make them."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_code(self, *, org_id, user_id, code_hash: str, expires_at: datetime) -> None:
        from app.discord_integration.infrastructure.orm_models import MemberLinkCodeOrmModel as Code
        from app.platform_core.shared_kernel.utils import new_uuid7

        # A new code supersedes the member's outstanding ones.
        await self._session.execute(
            update(Code).where(Code.org_id == org_id, Code.user_id == user_id, Code.consumed_at.is_(None))
            .values(consumed_at=utcnow()))
        self._session.add(Code(id=new_uuid7(), org_id=org_id, user_id=user_id, code_hash=code_hash,
                               created_at=utcnow(), expires_at=expires_at))
        await self._session.flush()

    async def consume_code(self, code_hash: str) -> tuple | None:
        """Atomically uses a live code: (org_id, user_id), or None if unknown, used or expired."""
        from app.discord_integration.infrastructure.orm_models import MemberLinkCodeOrmModel as Code

        now = utcnow()
        row = (await self._session.execute(
            update(Code).where(Code.code_hash == code_hash, Code.consumed_at.is_(None), Code.expires_at > now)
            .values(consumed_at=now).returning(Code.org_id, Code.user_id))).first()
        return (row[0], row[1]) if row else None

    async def get_by_discord_user(self, *, org_id, discord_user_id: str):
        from app.discord_integration.infrastructure.orm_models import MemberLinkOrmModel as Link

        return await self._session.scalar(
            select(Link).where(Link.org_id == org_id, Link.discord_user_id == discord_user_id))

    async def get_by_user(self, *, org_id, user_id):
        from app.discord_integration.infrastructure.orm_models import MemberLinkOrmModel as Link

        return await self._session.get(Link, (org_id, user_id))

    async def save(self, *, org_id, user_id, discord_user_id: str, discord_guild_id: str):
        from app.discord_integration.infrastructure.orm_models import MemberLinkOrmModel as Link

        link = await self._session.get(Link, (org_id, user_id))
        if link is None:
            link = Link(org_id=org_id, user_id=user_id)
            self._session.add(link)
        link.discord_user_id = discord_user_id
        link.linked_in_discord_guild_id = discord_guild_id
        link.linked_at = utcnow()
        await self._session.flush()
        return link

    async def delete(self, *, org_id, user_id) -> bool:
        from app.discord_integration.infrastructure.orm_models import MemberLinkOrmModel as Link

        link = await self._session.get(Link, (org_id, user_id))
        if link is None:
            return False
        await self._session.delete(link)
        await self._session.flush()
        return True

    async def list_for_org(self, org_id) -> list:
        from app.discord_integration.infrastructure.orm_models import MemberLinkOrmModel as Link

        return list(await self._session.scalars(select(Link).where(Link.org_id == org_id).order_by(Link.linked_at)))
