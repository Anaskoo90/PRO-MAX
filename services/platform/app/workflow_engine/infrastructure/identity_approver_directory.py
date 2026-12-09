"""Anti-Corruption Layer to Identity for approval eligibility: lists the active users of
an organization by id only. Nothing of Identity's types leaves this file."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select

from app.identity.domain.entities import UserStatus
from app.identity.infrastructure.orm_models import UserOrmModel
from app.identity.infrastructure.unit_of_work import IdentityUnitOfWork


class IdentityApproverDirectoryAdapter:
    def __init__(self, identity_uow_factory: Callable[[], IdentityUnitOfWork]) -> None:
        self._identity_uow_factory = identity_uow_factory

    async def list_active_user_ids(self, *, org_id: UUID, offset: int, limit: int) -> list[UUID]:
        """One page of the organization's active, not deleted users, in a stable order.

        Filtered in SQL, so a page is empty only when there are no more active users (the
        caller stops there); uses ix_users_org_status.
        """
        stmt = (
            select(UserOrmModel.id)
            .where(
                UserOrmModel.org_id == org_id,
                UserOrmModel.status == UserStatus.ACTIVE.value,
                UserOrmModel.deleted_at.is_(None),
            )
            .order_by(UserOrmModel.created_at, UserOrmModel.id)
            .offset(offset)
            .limit(limit)
        )
        async with self._identity_uow_factory() as uow:
            return list((await uow.session.execute(stmt)).scalars().all())
