"""SQLAlchemy-backed implementations of the Identity repository Protocols."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.identity.domain.entities import (
    EmailChangeRequest,
    EmailVerificationToken,
    MfaFactor,
    PasswordHistoryEntry,
    PasswordResetToken,
    Session,
    User,
)
from app.identity.domain.exceptions import EmailAlreadyInUseError, UsernameTakenError
from app.identity.domain.repositories import SignInOption
from app.identity.infrastructure import mappers
from app.identity.infrastructure.orm_models import (
    EmailChangeRequestOrmModel,
    EmailVerificationTokenOrmModel,
    MfaFactorOrmModel,
    OrganizationOrmModel,
    PasswordHistoryOrmModel,
    PasswordResetTokenOrmModel,
    SessionOrmModel,
    UserOrmModel,
)
from app.platform_core.api.sorting import SortField
from app.platform_core.persistence.optimistic_lock import claim_version
from app.platform_core.shared_kernel.types import EntityId, OrgId
from app.platform_core.shared_kernel.utils import utcnow

# Only fields with a real, indexed-or-plain column behind them — same
# discipline as ticket_system's _SORTABLE_COLUMNS (Phase 2A).
_USER_SORTABLE_COLUMNS = {
    "created_at": UserOrmModel.created_at,
    "display_name": UserOrmModel.display_name,
    "email": UserOrmModel.email,
}


class SqlAlchemyUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, user_id: EntityId) -> User | None:
        row = await self._session.get(UserOrmModel, user_id)
        return mappers.user_to_domain(row) if row and row.deleted_at is None else None

    async def get_by_id_for_share(self, user_id: EntityId) -> User | None:
        stmt = (
            select(UserOrmModel)
            .where(UserOrmModel.id == user_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.user_to_domain(row) if row and row.deleted_at is None else None

    async def get_by_id_for_update(self, user_id: EntityId) -> User | None:
        stmt = (
            select(UserOrmModel)
            .where(UserOrmModel.id == user_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.user_to_domain(row) if row and row.deleted_at is None else None

    async def get_by_email(self, org_id: OrgId, email: str) -> User | None:
        stmt = select(UserOrmModel).where(
            UserOrmModel.org_id == org_id,
            UserOrmModel.email == email,
            UserOrmModel.deleted_at.is_(None),
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.user_to_domain(row) if row else None

    async def list_sign_in_options_for_email(self, email: str) -> list[SignInOption]:
        """Every organization in which this email address has a (non-deleted) account.
        Deliberately cross-tenant: used only to email that list to the address itself, never
        to return it to the caller."""
        stmt = (
            select(UserOrmModel, OrganizationOrmModel.name, OrganizationOrmModel.slug,
                   OrganizationOrmModel.status)
            .join(OrganizationOrmModel, OrganizationOrmModel.id == UserOrmModel.org_id)
            .where(
                UserOrmModel.email == email,
                UserOrmModel.deleted_at.is_(None),
                OrganizationOrmModel.deleted_at.is_(None),
            )
            .order_by(OrganizationOrmModel.created_at)
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            SignInOption(
                user=mappers.user_to_domain(user), org_name=name, org_slug=slug,
                org_status=str(status),
            )
            for user, name, slug, status in rows
        ]

    async def list_by_org(self, org_id: OrgId, *, offset: int = 0, limit: int = 50) -> list[User]:
        stmt = (
            select(UserOrmModel)
            .where(UserOrmModel.org_id == org_id, UserOrmModel.deleted_at.is_(None))
            .order_by(UserOrmModel.created_at)
            .offset(offset)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.user_to_domain(r) for r in rows]

    async def search(
        self,
        org_id: OrgId,
        *,
        query: str | None = None,
        status: str | None = None,
        sort: list[SortField] | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[User], int]:
        filters = [UserOrmModel.org_id == org_id, UserOrmModel.deleted_at.is_(None)]
        if status is not None:
            filters.append(UserOrmModel.status == status)
        if query:
            pattern = f"%{query}%"
            filters.append(or_(UserOrmModel.display_name.ilike(pattern), UserOrmModel.email.ilike(pattern)))

        count_stmt = select(func.count()).select_from(UserOrmModel).where(*filters)
        total = (await self._session.execute(count_stmt)).scalar_one()

        stmt = select(UserOrmModel).where(*filters)
        for sort_field in sort or []:
            column = _USER_SORTABLE_COLUMNS[sort_field.field]
            stmt = stmt.order_by(column.desc() if sort_field.descending else column.asc())
        if not sort:
            stmt = stmt.order_by(UserOrmModel.display_name.asc())
        stmt = stmt.offset(offset).limit(limit)

        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.user_to_domain(r) for r in rows], total

    async def get_by_username(self, org_id: OrgId, username: str) -> User | None:
        stmt = select(UserOrmModel).where(
            UserOrmModel.org_id == org_id,
            func.lower(UserOrmModel.username) == username.lower(),
            UserOrmModel.deleted_at.is_(None),
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.user_to_domain(row) if row else None

    async def update_identity(self, user: User) -> None:
        """``update`` for a change to the user's email or username, flushed now so a
        concurrent change that took the same value first surfaces as a domain error
        instead of an IntegrityError (HTTP 500) at commit. The unique indexes, not the
        service's pre-check, are what make the value unique."""
        await self.update(user)
        try:
            async with self._session.begin_nested():
                await self._session.flush()
        except IntegrityError as exc:
            constraint = _violated_constraint(exc)
            if constraint == "ux_users_org_username":
                raise UsernameTakenError() from exc
            if constraint == "uq_users_org_email":
                raise EmailAlreadyInUseError() from exc
            raise

    async def add(self, user: User) -> None:
        self._session.add(mappers.user_to_orm(user))

    async def update(self, user: User) -> None:
        """Optimistic-lock update: `user.version` is the version the
        aggregate was loaded with. If the stored row has since moved past
        it, this is a concurrent modification — raise rather than overwrite."""
        row = await claim_version(
            self._session, UserOrmModel, user.id, user.version, entity_name="User"
        )
        mappers.user_to_orm(user, row)
        row.version = user.version + 1
        user.version += 1


class SqlAlchemySessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, session_id: EntityId) -> Session | None:
        row = await self._session.get(SessionOrmModel, session_id)
        return mappers.session_to_domain(row) if row else None

    async def get_by_refresh_token_hash(self, refresh_token_hash: str) -> Session | None:
        # populate_existing: a diagnostic re-read inside one transaction (e.g. after losing a
        # rotation race) must see the committed state, not a row the identity map cached earlier.
        stmt = (
            select(SessionOrmModel)
            .where(SessionOrmModel.refresh_token_hash == refresh_token_hash)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.session_to_domain(row) if row else None

    async def list_active_for_user(self, user_id: EntityId) -> list[Session]:
        stmt = select(SessionOrmModel).where(
            SessionOrmModel.user_id == user_id, SessionOrmModel.revoked_at.is_(None)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.session_to_domain(r) for r in rows]

    async def revoke_all_for_org(self, org_id: EntityId) -> int:
        """Revoke every still-active session of every user in the organization
        with one UPDATE (a tenant can have thousands; loading and revoking them
        one by one would be slow and hold row locks for longer). Returns the
        number of sessions revoked."""
        stmt = (
            update(SessionOrmModel)
            .where(
                SessionOrmModel.revoked_at.is_(None),
                SessionOrmModel.user_id.in_(select(UserOrmModel.id).where(UserOrmModel.org_id == org_id)),
            )
            .values(revoked_at=utcnow())
            .returning(SessionOrmModel.id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def claim_for_rotation(self, refresh_token_hash: str) -> Session | None:
        """The single arbiter of "who spends this refresh token": one conditional UPDATE that ends
        the live session and marks it rotated. It takes the row lock, so a concurrent request with
        the same token waits for this transaction and then matches nothing (READ COMMITTED
        re-evaluates the predicate) - a token can be claimed exactly once."""
        now = utcnow()
        stmt = (
            update(SessionOrmModel)
            .where(
                SessionOrmModel.refresh_token_hash == refresh_token_hash,
                SessionOrmModel.revoked_at.is_(None),
                SessionOrmModel.expires_at > now,
            )
            .values(revoked_at=now, rotated_at=now)
            .returning(SessionOrmModel)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalars().first()
        return mappers.session_to_domain(row) if row else None

    async def revoke_family(self, family_id: EntityId) -> int:
        """Revoke every live session of a family (at most one, by DB constraint); not a rotation."""
        stmt = (
            update(SessionOrmModel)
            .where(SessionOrmModel.family_id == family_id, SessionOrmModel.revoked_at.is_(None))
            .values(revoked_at=utcnow())
            .returning(SessionOrmModel.id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def lock_family(self, family_id: EntityId) -> None:
        # Transaction-scoped advisory lock keyed on the family id: it exists independently of
        # any row, so it also covers the successor a concurrent rotation has not inserted yet
        # (a row lock on a live session cannot: a revocation that runs on a snapshot taken
        # before that insert never sees the new row).
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"identity.session_family:{family_id}"},
        )

    async def revoke_all_for_user_except_family(
        self, user_id: EntityId, keep_family_id: EntityId | None
    ) -> int:
        """Revoke every live session of the user except those of ``keep_family_id`` (None:
        revoke all), in one statement."""
        conditions = [SessionOrmModel.user_id == user_id, SessionOrmModel.revoked_at.is_(None)]
        if keep_family_id is not None:
            conditions.append(SessionOrmModel.family_id != keep_family_id)
        stmt = (
            update(SessionOrmModel)
            .where(*conditions)
            .values(revoked_at=utcnow())
            .returning(SessionOrmModel.id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def revoke_all_for_user(self, user_id: EntityId) -> int:
        stmt = (
            update(SessionOrmModel)
            .where(SessionOrmModel.user_id == user_id, SessionOrmModel.revoked_at.is_(None))
            .values(revoked_at=utcnow())
            .returning(SessionOrmModel.id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.execute(stmt)).all())

    async def delete_dead_families(
        self,
        *,
        now: datetime,
        keep_normal: timedelta,
        keep_remember_me: timedelta,
        limit: int,
        lock_timeout_ms: int,
        exclude_family_ids: Sequence[EntityId] = (),
    ) -> tuple[int, int, list[EntityId]] | None:
        """Delete up to ``limit`` whole token families that can never be used again.

        A family qualifies only if (a) its root - the login's first session - was created
        longer ago than the absolute lifetime plus retention (``keep_*``), and (b) none of its
        sessions is live (unrevoked and unexpired), re-checked inside the DELETE itself. Live
        sessions are never deleted, a family's root is never deleted before the family's
        absolute deadline, and rotated rows of a living family stay (replay detection needs
        them).

        Locking (review finding L1): every row of a candidate family is locked with
        FOR UPDATE SKIP LOCKED, and only families whose rows were ALL obtained are deleted.
        A family with any row locked by another transaction is skipped - returned so the
        caller excludes it for the rest of the run - instead of making the batch wait and
        time out, which used to stop the whole cleanup behind one lock.

        Returns (families deleted, rows deleted, families skipped because locked), or None if
        another cleanup holds the cluster-wide cleanup lock.
        """
        acquired = (
            await self._session.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended('identity.session_cleanup', 0))")
            )
        ).scalar_one()
        if not acquired:
            return None
        await self._session.execute(text(f"SET LOCAL lock_timeout = '{int(lock_timeout_ms)}ms'"))
        params = {
            "now": now,
            "keep_normal": keep_normal,
            "keep_remember_me": keep_remember_me,
            "limit": limit,
            "exclude": [str(family_id) for family_id in exclude_family_ids],
        }
        candidates = [
            row.family_id
            for row in (
                await self._session.execute(
                    text(
                        """
                        SELECT root.family_id
                        FROM identity.sessions AS root
                        WHERE root.id = root.family_id
                          AND root.family_id <> ALL(CAST(:exclude AS uuid[]))
                          AND root.created_at < CAST(:now AS timestamptz)
                              - CASE WHEN root.remember_me THEN CAST(:keep_remember_me AS interval)
                                     ELSE CAST(:keep_normal AS interval) END
                          AND NOT EXISTS (
                              SELECT 1 FROM identity.sessions AS live
                              WHERE live.family_id = root.family_id
                                AND live.revoked_at IS NULL
                                AND live.expires_at > CAST(:now AS timestamptz))
                        ORDER BY root.created_at
                        LIMIT :limit
                        FOR UPDATE OF root SKIP LOCKED
                        """
                    ),
                    params,
                )
            ).all()
        ]
        if not candidates:
            return 0, 0, []
        family_ids = [str(family_id) for family_id in candidates]
        totals = {
            row.family_id: row.total
            for row in (
                await self._session.execute(
                    text(
                        "SELECT family_id, count(*) AS total FROM identity.sessions "
                        "WHERE family_id = ANY(CAST(:families AS uuid[])) GROUP BY family_id"
                    ),
                    {"families": family_ids},
                )
            ).all()
        }
        obtained = {
            row.family_id: row.locked
            for row in (
                await self._session.execute(
                    text(
                        "SELECT family_id, count(*) AS locked FROM ("
                        "  SELECT family_id FROM identity.sessions "
                        "  WHERE family_id = ANY(CAST(:families AS uuid[])) "
                        "  FOR UPDATE SKIP LOCKED) AS l GROUP BY family_id"
                    ),
                    {"families": family_ids},
                )
            ).all()
        }
        complete = [f for f in candidates if obtained.get(f, 0) == totals.get(f, 0)]
        skipped = [f for f in candidates if f not in complete]
        rows = []
        if complete:
            rows = (
                await self._session.execute(
                    text(
                        """
                        DELETE FROM identity.sessions AS s
                        WHERE s.family_id = ANY(CAST(:families AS uuid[]))
                          AND NOT EXISTS (
                              SELECT 1 FROM identity.sessions AS live
                              WHERE live.family_id = s.family_id
                                AND live.revoked_at IS NULL
                                AND live.expires_at > CAST(:now AS timestamptz))
                        RETURNING s.family_id
                        """
                    ),
                    {"families": [str(f) for f in complete], "now": now},
                )
            ).all()
        return len({row.family_id for row in rows}), len(rows), skipped

    async def add(self, session: Session) -> None:
        self._session.add(mappers.session_to_orm(session))

    async def update(self, session: Session) -> None:
        row = await self._session.get(SessionOrmModel, session.id)
        if row is None:
            raise ValueError(f"Session {session.id} not found for update")
        mappers.session_to_orm(session, row)


class SqlAlchemyMfaFactorRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, factor_id: EntityId) -> MfaFactor | None:
        row = await self._session.get(MfaFactorOrmModel, factor_id)
        return mappers.mfa_factor_to_domain(row) if row else None

    async def list_for_user(self, user_id: EntityId) -> list[MfaFactor]:
        stmt = select(MfaFactorOrmModel).where(MfaFactorOrmModel.user_id == user_id)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.mfa_factor_to_domain(r) for r in rows]

    async def add(self, factor: MfaFactor) -> None:
        self._session.add(mappers.mfa_factor_to_orm(factor))

    async def update(self, factor: MfaFactor) -> None:
        row = await self._session.get(MfaFactorOrmModel, factor.id)
        if row is None:
            raise ValueError(f"MfaFactor {factor.id} not found for update")
        mappers.mfa_factor_to_orm(factor, row)

    async def delete(self, factor_id: EntityId) -> None:
        row = await self._session.get(MfaFactorOrmModel, factor_id)
        if row is not None:
            await self._session.delete(row)


def _violated_constraint(exc: IntegrityError) -> str | None:
    """Name of the violated constraint or index, from asyncpg's error detail."""
    original = getattr(exc.orig, "__cause__", None) or exc.orig
    return getattr(original, "constraint_name", None)


class SqlAlchemyEmailChangeRequestRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, request: EmailChangeRequest) -> None:
        self._session.add(mappers.email_change_request_to_orm(request))

    async def get_by_token_hash(self, token_hash: str) -> EmailChangeRequest | None:
        stmt = select(EmailChangeRequestOrmModel).where(
            EmailChangeRequestOrmModel.token_hash == token_hash
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.email_change_request_to_domain(row) if row else None

    async def invalidate_outstanding_for_user(self, user_id: EntityId) -> None:
        """A new request supersedes every earlier one: only the newest link works."""
        stmt = (
            update(EmailChangeRequestOrmModel)
            .where(
                EmailChangeRequestOrmModel.user_id == user_id,
                EmailChangeRequestOrmModel.consumed_at.is_(None),
            )
            .values(consumed_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        await self._session.execute(stmt)

    async def consume(self, request_id: EntityId) -> datetime | None:
        """Atomic single use: one conditional UPDATE that matches only an unused,
        unexpired request; of two concurrent confirmations exactly one gets a timestamp."""
        now = utcnow()
        stmt = (
            update(EmailChangeRequestOrmModel)
            .where(
                EmailChangeRequestOrmModel.id == request_id,
                EmailChangeRequestOrmModel.consumed_at.is_(None),
                EmailChangeRequestOrmModel.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(EmailChangeRequestOrmModel.consumed_at)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()


class SqlAlchemyEmailVerificationTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_token_hash(self, token_hash: str) -> EmailVerificationToken | None:
        stmt = select(EmailVerificationTokenOrmModel).where(
            EmailVerificationTokenOrmModel.token_hash == token_hash
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.email_verification_token_to_domain(row) if row else None

    async def add(self, token: EmailVerificationToken) -> None:
        self._session.add(mappers.email_verification_token_to_orm(token))

    async def consume(self, token_id: EntityId) -> datetime | None:
        """Atomically consume the token: one conditional UPDATE that matches only an unused,
        unexpired token and takes its row lock, so of two concurrent requests exactly one gets
        a timestamp back; the other waits, re-evaluates the predicate and gets None."""
        now = utcnow()
        stmt = (
            update(EmailVerificationTokenOrmModel)
            .where(
                EmailVerificationTokenOrmModel.id == token_id,
                EmailVerificationTokenOrmModel.consumed_at.is_(None),
                EmailVerificationTokenOrmModel.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(EmailVerificationTokenOrmModel.consumed_at)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def update(self, token: EmailVerificationToken) -> None:
        row = await self._session.get(EmailVerificationTokenOrmModel, token.id)
        if row is None:
            raise ValueError(f"EmailVerificationToken {token.id} not found for update")
        mappers.email_verification_token_to_orm(token, row)

    async def invalidate_outstanding_for_user(self, user_id: EntityId) -> None:
        from app.platform_core.shared_kernel.utils import utcnow

        stmt = (
            update(EmailVerificationTokenOrmModel)
            .where(
                EmailVerificationTokenOrmModel.user_id == user_id,
                EmailVerificationTokenOrmModel.consumed_at.is_(None),
            )
            .values(consumed_at=utcnow())
        )
        await self._session.execute(stmt)


class SqlAlchemyPasswordResetTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_token_hash(self, token_hash: str) -> PasswordResetToken | None:
        stmt = select(PasswordResetTokenOrmModel).where(PasswordResetTokenOrmModel.token_hash == token_hash)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return mappers.password_reset_token_to_domain(row) if row else None

    async def add(self, token: PasswordResetToken) -> None:
        self._session.add(mappers.password_reset_token_to_orm(token))

    async def consume(self, token_id: EntityId) -> datetime | None:
        """Atomically consume the token: one conditional UPDATE that matches only an unused,
        unexpired token and takes its row lock, so of two concurrent requests exactly one gets
        a timestamp back; the other waits, re-evaluates the predicate and gets None."""
        now = utcnow()
        stmt = (
            update(PasswordResetTokenOrmModel)
            .where(
                PasswordResetTokenOrmModel.id == token_id,
                PasswordResetTokenOrmModel.consumed_at.is_(None),
                PasswordResetTokenOrmModel.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(PasswordResetTokenOrmModel.consumed_at)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def update(self, token: PasswordResetToken) -> None:
        row = await self._session.get(PasswordResetTokenOrmModel, token.id)
        if row is None:
            raise ValueError(f"PasswordResetToken {token.id} not found for update")
        mappers.password_reset_token_to_orm(token, row)

    async def invalidate_outstanding_for_user(self, user_id: EntityId) -> None:
        from app.platform_core.shared_kernel.utils import utcnow

        stmt = (
            update(PasswordResetTokenOrmModel)
            .where(
                PasswordResetTokenOrmModel.user_id == user_id,
                PasswordResetTokenOrmModel.consumed_at.is_(None),
            )
            .values(consumed_at=utcnow())
        )
        await self._session.execute(stmt)


class SqlAlchemyPasswordHistoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def recent_for_user(self, user_id: EntityId, *, limit: int = 5) -> list[PasswordHistoryEntry]:
        stmt = (
            select(PasswordHistoryOrmModel)
            .where(PasswordHistoryOrmModel.user_id == user_id)
            .order_by(PasswordHistoryOrmModel.created_at.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [mappers.password_history_to_domain(r) for r in rows]

    async def add(self, entry: PasswordHistoryEntry) -> None:
        self._session.add(mappers.password_history_to_orm(entry))
