# ruff: noqa: E501, F811  -- long SQL literals; `database`/`template_at_0015` are imported fixtures
"""M1: a failed migration run must never leave the database claiming a version whose
security invariants are missing (real PostgreSQL, throwaway databases, real alembic CLI).

Failures are injected with ordinary database objects, not test hooks in the migrations:
* a reporting view that depends on sessions.family_id makes the 0016 downgrade's
  DROP COLUMN fail - after the point where the old downgrade had already committed
  (autocommit_block) the removal of the indexes and the CHECK;
* a table that occupies the name of one of 0016's indexes makes CREATE INDEX ... IF NOT
  EXISTS silently skip that index during an upgrade, after the concurrent builds committed.
"""

from __future__ import annotations

import asyncpg
import pytest

from tests.identity.integration.test_migration_0016_session_families import (  # noqa: F401
    _alembic,
    _dsn,
    database,
    template_at_0015,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

SESSION_INVARIANTS = {
    "ux_sessions_refresh_token_hash",
    "ux_sessions_one_active_per_family",
    "ix_sessions_family_id",
}
SESSION_CHECK = "ck_sessions_rotated_implies_revoked"


async def _state(conn) -> dict:
    indexes = {
        r["relname"]
        for r in await conn.fetch(
            "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'identity' AND i.indisvalid AND i.indrelid = 'identity.sessions'::regclass"
        )
    }
    checks = {
        r["conname"]
        for r in await conn.fetch(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'identity.sessions'::regclass "
            "AND contype = 'c' AND convalidated"
        )
    }
    version = await conn.fetchval("SELECT version_num FROM identity.alembic_version")
    return {"indexes": indexes, "checks": checks, "version": version}


def _assert_0016_invariants(state: dict) -> None:
    missing = (SESSION_INVARIANTS - state["indexes"]) | ({SESSION_CHECK} - state["checks"])
    assert not missing, f"version {state['version']} but missing {sorted(missing)}"


async def test_a_downgrade_that_fails_after_dropping_indexes_keeps_every_invariant(database) -> None:
    name, conn = database
    assert _alembic(name, "upgrade", "head").returncode == 0
    await conn.execute("CREATE VIEW identity.v_session_families AS SELECT id, family_id FROM identity.sessions")

    failed = _alembic(name, "downgrade", "0015")

    assert failed.returncode != 0  # the view blocks DROP COLUMN family_id
    state = await _state(conn)
    assert int(state["version"]) >= 16
    _assert_0016_invariants(state)  # the old downgrade left these dropped at "0016"

    # Whatever happened, a later upgrade leaves a fully consistent head.
    await conn.execute("DROP VIEW identity.v_session_families")
    assert _alembic(name, "upgrade", "head").returncode == 0
    _assert_0016_invariants(await _state(conn))


async def test_upgrade_fails_loudly_and_reruns_cleanly_when_an_index_could_not_be_built(database) -> None:
    name, conn = database
    # Occupy the name of one required index: CREATE INDEX ... IF NOT EXISTS would skip it.
    await conn.execute("CREATE TABLE identity.ix_sessions_family_id (x int)")

    failed = _alembic(name, "upgrade", "head")

    assert failed.returncode != 0, "upgrade must not report success with an invariant missing"
    assert "ix_sessions_family_id" in failed.stdout + failed.stderr
    assert await conn.fetchval("SELECT version_num FROM identity.alembic_version") == "0015"

    await conn.execute("DROP TABLE identity.ix_sessions_family_id")
    assert _alembic(name, "upgrade", "head").returncode == 0
    state = await _state(conn)
    assert state["version"] == "0019" or int(state["version"]) >= 18
    _assert_0016_invariants(state)


async def test_any_alembic_run_refuses_a_database_whose_invariants_are_missing(database) -> None:
    """A database damaged earlier (by hand, or by an older migration release) is reported by
    the next alembic run instead of being accepted silently."""
    name, conn = database
    assert _alembic(name, "upgrade", "head").returncode == 0
    head = await conn.fetchval("SELECT version_num FROM identity.alembic_version")
    await conn.execute("DROP INDEX identity.ux_sessions_one_active_per_family")

    result = _alembic(name, "upgrade", "head")

    assert result.returncode != 0
    assert "ux_sessions_one_active_per_family" in result.stdout + result.stderr
    # Documented repair: step back below 0016 and forward again.
    assert _alembic(name, "downgrade", "0015").returncode == 0
    assert _alembic(name, "upgrade", head).returncode == 0
    _assert_0016_invariants(await _state(conn))


async def test_downgrade_to_base_completes(template_at_0015) -> None:
    """0001's downgrade dropped the schema that holds alembic_version, so 'downgrade base'
    always failed at the very last step."""
    import uuid

    name = f"gd_base_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(_dsn("postgres"))
    await admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template_at_0015}"')
    try:
        assert _alembic(name, "upgrade", "head").returncode == 0
        result = _alembic(name, "downgrade", "base")
        assert result.returncode == 0, result.stderr[-1500:]
        conn = await asyncpg.connect(_dsn(name))
        try:
            assert await conn.fetchval("SELECT count(*) FROM identity.alembic_version") == 0
            tables = await conn.fetchval(
                "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'identity' "
                "AND table_name <> 'alembic_version'"
            )
            assert tables == 0
        finally:
            await conn.close()
        assert _alembic(name, "upgrade", "head").returncode == 0  # and back up from nothing
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def test_0019_keeps_historical_self_approvals_but_refuses_new_ones(database) -> None:
    import uuid

    name, conn = database
    assert _alembic(name, "upgrade", "0018").returncode == 0
    requester = uuid.uuid4()
    await conn.execute("SET session_replication_role = replica")  # no FK targets needed
    await conn.execute(
        "INSERT INTO workflow_engine.workflow_approval_requests (id, transition_id, task_id, requested_by, status, "
        "decided_by, decided_at, reason) VALUES ($1, $2, $3, $4, 'approved', $4, now(), 'legacy')",
        uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), requester,
    )
    pending = uuid.uuid4()
    await conn.execute(
        "INSERT INTO workflow_engine.workflow_approval_requests (id, transition_id, task_id, requested_by, status, reason) "
        "VALUES ($1, $2, $3, $4, 'pending', '')",
        pending, uuid.uuid4(), uuid.uuid4(), requester,
    )
    await conn.execute("SET session_replication_role = origin")

    result = _alembic(name, "upgrade", "head")

    assert result.returncode == 0, result.stderr[-1500:]
    assert "approved by their own requester" in result.stdout + result.stderr
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "UPDATE workflow_engine.workflow_approval_requests SET status = 'approved', "
            "decided_by = requested_by, decided_at = now() WHERE id = $1",
            pending,
        )
