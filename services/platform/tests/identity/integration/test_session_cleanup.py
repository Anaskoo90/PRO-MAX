"""C13: expired-session cleanup against real PostgreSQL.

Families are seeded with explicit ages and states (real users, real constraints). The
job under test is the real SessionCleanupService on the application's unit of work.
"""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from datetime import timedelta

import asyncpg
import pytest
from app.identity.application.authentication import AuthPolicy
from app.identity.application.session_cleanup import SessionCleanupConfig, SessionCleanupService
from app.main import identity_module
from sqlalchemy import text
from sqlalchemy.engine import make_url

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.identity.integration.conftest import TEST_DATABASE_URL

# One per test run, shared by every service instance in this module.
_REFRESH_TOKEN_PEPPER = secrets.token_urlsafe(32)

pytestmark = pytest.mark.asyncio(loop_scope="session")

_URL = make_url(TEST_DATABASE_URL)
_DSN = f"postgresql://{_URL.username}:{_URL.password}@{_URL.host}:{_URL.port or 5432}/{_URL.database}"


def _service(**config) -> SessionCleanupService:
    return SessionCleanupService(
        uow_factory=identity_module._uow_factory,
        # 7 days, 90 with remember-me
        policy=AuthPolicy(refresh_token_pepper=_REFRESH_TOKEN_PEPPER),
        config=SessionCleanupConfig(retention=timedelta(days=30), **config),
    )


async def _exec(sql: str, **params):
    async with identity_module._uow_factory() as uow:
        result = await uow.session.execute(text(sql), params)
        await uow.commit()
        return result


async def _family(user_id, *, root_age_days: float, remember_me: bool = False, rotations: int = 2,
                  live: bool = False, revoked: bool = True, legacy_long_expiry: bool = False) -> uuid.UUID:
    """A login: the root plus `rotations` successors. All but the last are rotated. The last
    is live (unrevoked, unexpired), or revoked, or (revoked=False) merely expired."""
    family = uuid.uuid4()
    rows = rotations + 1
    for i in range(rows):
        session_id = family if i == 0 else uuid.uuid4()
        last = i == rows - 1
        created = f"now() - interval '{root_age_days} days' + interval '{i} hours'"
        if last and live:
            expires = "now() + interval '400 days'" if legacy_long_expiry else "now() + interval '1 hour'"
            revoked_at, rotated_at = "NULL", "NULL"
        elif last:
            expires = f"{created} + interval '12 hours'"
            revoked_at = f"{created} + interval '1 hour'" if revoked else "NULL"
            rotated_at = "NULL"
        else:
            expires = f"{created} + interval '12 hours'"
            revoked_at = rotated_at = f"{created} + interval '1 hour'"
        await _exec(
            "INSERT INTO identity.sessions (id, family_id, user_id, refresh_token_hash, device_info, ip_address, "
            f"remember_me, created_at, expires_at, revoked_at, rotated_at) VALUES (:id, :f, :u, :h, '{{}}'::jsonb, "
            f"'198.51.100.1', :rm, {created}, {expires}, {revoked_at}, {rotated_at})",
            id=session_id, f=family, u=user_id, h=f"cleanup-{uuid.uuid4().hex}", rm=remember_me,
        )
    return family


async def _rows(family) -> int:
    async with identity_module._uow_factory() as uow:
        return (await uow.session.execute(
            text("SELECT count(*) FROM identity.sessions WHERE family_id = :f"), {"f": family}
        )).scalar_one()


async def test_retention_rules(http_env) -> None:
    user = (await http_env.create_tenant("cleanup-rules")).user.id
    dead_old = await _family(user, root_age_days=40)  # 7 + 30 days passed
    dead_recent = await _family(user, root_age_days=20)  # logged out, still within deadline + retention
    remember_kept = await _family(user, root_age_days=100, remember_me=True)  # < 90 + 30
    remember_old = await _family(user, root_age_days=130, remember_me=True)
    expired_unrevoked = await _family(user, root_age_days=40, revoked=False)  # never revoked, just expired
    live_legacy = await _family(user, root_age_days=400, live=True, legacy_long_expiry=True)
    live_recent = await _family(user, root_age_days=0.5, live=True)

    report = await _service().run_once()

    assert await _rows(dead_old) == 0
    assert await _rows(remember_old) == 0
    assert await _rows(expired_unrevoked) == 0
    assert await _rows(dead_recent) == 3  # root kept until the deadline (+ retention)
    assert await _rows(remember_kept) == 3
    assert await _rows(live_legacy) == 3  # a live session is never deleted, however old
    assert await _rows(live_recent) == 3
    assert report.families_deleted >= 3 and report.sessions_deleted >= 9
    assert report.errors == []

    again = await _service().run_once()  # idempotent
    assert again.families_deleted == 0 or again.families_deleted < report.families_deleted
    assert await _rows(live_legacy) == 3 and await _rows(dead_recent) == 3


async def test_batches_and_the_per_run_limit(http_env) -> None:
    user = (await http_env.create_tenant("cleanup-batches")).user.id
    families = [await _family(user, root_age_days=50, rotations=1) for _ in range(5)]

    first = await _service(batch_size=2, max_batches_per_run=2).run_once()
    assert first.batches == 2 and first.reached_batch_limit
    assert sum([await _rows(f) == 0 for f in families]) == 4  # oldest first, 2 x 2

    await _service(batch_size=2, max_batches_per_run=2).run_once()
    assert all([await _rows(f) == 0 for f in families])


async def test_a_family_locked_by_an_active_transaction_is_skipped_without_waiting(http_env) -> None:
    user = (await http_env.create_tenant("cleanup-locked")).user.id
    locked = await _family(user, root_age_days=60)
    other = await _family(user, root_age_days=60)
    holder = await asyncpg.connect(_DSN)
    tx = holder.transaction()
    await tx.start()
    await holder.execute("SELECT 1 FROM identity.sessions WHERE id = $1 FOR UPDATE", locked)
    try:
        started = time.monotonic()
        await _service().run_once()
        assert time.monotonic() - started < 1.5
        assert await _rows(locked) == 3  # skipped
        assert await _rows(other) == 0
    finally:
        await tx.rollback()
        await holder.close()
    await _service().run_once()
    assert await _rows(locked) == 0  # picked up by the next run


async def test_a_row_lock_held_elsewhere_is_skipped_instead_of_blocking(http_env) -> None:
    """A lock on a non-root row of an eligible family: that family is skipped (reported),
    without waiting for the lock and without a lock timeout, and picked up later."""
    user = (await http_env.create_tenant("cleanup-timeout")).user.id
    family = await _family(user, root_age_days=60)
    successor = await _exec(
        "SELECT id FROM identity.sessions WHERE family_id = :f AND id <> :f LIMIT 1", f=family
    )
    successor_id = successor.scalar_one()
    holder = await asyncpg.connect(_DSN)
    tx = holder.transaction()
    await tx.start()
    await holder.execute("SELECT 1 FROM identity.sessions WHERE id = $1 FOR UPDATE", successor_id)
    try:
        started = time.monotonic()
        report = await _service(lock_timeout_ms=300).run_once()
        assert time.monotonic() - started < 3
        assert report.lock_timeouts == 0
        assert report.families_skipped_locked == 1
        assert await _rows(family) == 3  # untouched while locked
    finally:
        await tx.rollback()
        await holder.close()
    await _service().run_once()
    assert await _rows(family) == 0


async def test_concurrent_runs_never_collide(http_env) -> None:
    user = (await http_env.create_tenant("cleanup-concurrent")).user.id
    families = [await _family(user, root_age_days=45) for _ in range(6)]

    reports = await asyncio.gather(*[_service(batch_size=2).run_once() for _ in range(4)])

    assert all(r.errors == [] for r in reports)
    assert all([await _rows(f) == 0 for f in families])


async def test_a_run_skips_while_another_holds_the_cleanup_lock(http_env) -> None:
    user = (await http_env.create_tenant("cleanup-skip")).user.id
    family = await _family(user, root_age_days=45)
    holder = await asyncpg.connect(_DSN)
    tx = holder.transaction()
    await tx.start()
    await holder.execute("SELECT pg_advisory_xact_lock(hashtextextended('identity.session_cleanup', 0))")
    try:
        report = await _service().run_once()
        assert report.skipped_concurrent_run and report.families_deleted == 0
        assert await _rows(family) == 3
    finally:
        await tx.rollback()
        await holder.close()


async def test_replay_detection_still_works_after_a_cleanup(http_env) -> None:
    tenant = await http_env.create_tenant("cleanup-replay")
    first = await http_env.login_ok(tenant)
    rotated = (await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": first["refresh_token"]})).json()["data"]

    await _service().run_once()

    replay = await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 404
    current = await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": rotated["refresh_token"]})
    assert current.status_code == 404  # the replay revoked the family: its rows were still there


async def test_one_locked_family_does_not_stop_the_cleanup_of_the_others(http_env) -> None:
    """Audit L1: a lock on a NON-root row of the oldest family made every batch time out."""
    user = (await http_env.create_tenant("cleanup-starve")).user.id
    await _service().run_once()  # start from a clean slate
    stuck = await _family(user, root_age_days=400)
    others = [await _family(user, root_age_days=60) for _ in range(20)]
    successor_id = (
        await _exec("SELECT id FROM identity.sessions WHERE family_id = :f AND id <> :f LIMIT 1", f=stuck)
    ).scalar_one()
    holder = await asyncpg.connect(_DSN)
    tx = holder.transaction()
    await tx.start()
    await holder.execute("SELECT 1 FROM identity.sessions WHERE id = $1 FOR UPDATE", successor_id)
    try:
        started = time.monotonic()
        report = await _service(batch_size=5, lock_timeout_ms=300).run_once()
        assert time.monotonic() - started < 5
        assert all([await _rows(f) == 0 for f in others])  # progress despite the lock
        assert await _rows(stuck) == 3  # the locked family is left alone...
        assert report.families_skipped_locked >= 1  # ...and reported
    finally:
        await tx.rollback()
        await holder.close()
    await _service().run_once()
    assert await _rows(stuck) == 0  # picked up once the lock is gone
