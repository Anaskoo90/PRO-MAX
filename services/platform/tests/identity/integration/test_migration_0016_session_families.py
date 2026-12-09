# ruff: noqa: E501  -- long SQL string literals read better unwrapped
"""Migration 0016 (session families) on throwaway databases: upgrade, backfill, indexes,
old-code compatibility, pre-flight refusal and a full downgrade/upgrade round trip.

Each test clones a template database that is migrated to 0015 once. Databases are created
and dropped by the test itself (never touching the configured test database). Skipped when
the configured PostgreSQL user cannot create databases / bypass foreign keys.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import subprocess
import sys
import uuid

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy.engine import make_url

from tests.identity.integration.conftest import TEST_DATABASE_URL

pytestmark = pytest.mark.asyncio(loop_scope="session")

PLATFORM_ROOT = pathlib.Path(__file__).resolve().parents[3]
_URL = make_url(TEST_DATABASE_URL)


def _dsn(database: str) -> str:
    return (
        f"postgresql://{_URL.username}:{_URL.password}@{_URL.host}:{_URL.port or 5432}/{database}"
    )


def _alembic(database: str, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "DATABASE_URL": _URL.set(database=database).render_as_string(hide_password=False),
    }
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=PLATFORM_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def template_at_0015():
    name = f"gd_mig_tpl_{uuid.uuid4().hex[:8]}"
    try:
        admin = await asyncpg.connect(_dsn("postgres"))
    except Exception:
        pytest.skip("cannot reach PostgreSQL as an administrator")
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    except Exception:
        await admin.close()
        pytest.skip("the test database user cannot create databases")
    result = _alembic(name, "upgrade", "0015")
    if result.returncode != 0:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()
        pytest.fail(f"alembic upgrade 0015 failed:\n{result.stderr[-1500:]}")
    yield name
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
    await admin.close()


@pytest_asyncio.fixture(loop_scope="session")
async def database(template_at_0015):
    name = f"gd_mig_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(_dsn("postgres"))
    await admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template_at_0015}"')
    conn = await asyncpg.connect(_dsn(name))
    yield name, conn
    await conn.close()
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await admin.close()


async def _seed_sessions(conn, *, active: int, revoked: int, duplicate_hash: bool = False) -> None:
    # Sessions reference users; the migration does not care, so bypass the FK for the fixture rows.
    try:
        await conn.execute("SET session_replication_role = replica")
    except Exception:
        pytest.skip("the test database user cannot bypass foreign keys")
    for i in range(active + revoked):
        await conn.execute(
            "INSERT INTO identity.sessions (id, user_id, refresh_token_hash, device_info, ip_address, remember_me, "
            "created_at, expires_at, revoked_at) VALUES ($1, $2, $3, '{}'::jsonb, '10.0.0.1', false, now(), "
            "now() + interval '12 hours', $4)",
            uuid.uuid4(),
            uuid.uuid4(),
            f"hash-{i}" if not (duplicate_hash and i == 1) else "hash-0",
            None
            if i < active
            else __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        )
    await conn.execute("SET session_replication_role = origin")


async def _columns(conn) -> set[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_schema='identity' AND table_name='sessions'"
    )
    return {r["column_name"] for r in rows}


async def test_upgrade_backfills_families_and_creates_valid_indexes(database) -> None:
    name, conn = database
    await _seed_sessions(conn, active=5, revoked=20)

    result = _alembic(name, "upgrade", "0016")

    assert result.returncode == 0, result.stderr[-1500:]
    assert {"family_id", "rotated_at"} <= await _columns(conn)
    assert (
        await conn.fetchval(
            "SELECT count(*) FROM identity.sessions WHERE family_id IS DISTINCT FROM id"
        )
        == 0
    )
    assert (
        await conn.fetchval("SELECT count(*) FROM identity.sessions WHERE rotated_at IS NOT NULL")
        == 0
    )
    assert (
        await conn.fetchval("SELECT count(*) FROM identity.sessions WHERE revoked_at IS NULL") == 5
    )
    invalid = await conn.fetchval(
        "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname LIKE '%sessions%' AND NOT i.indisvalid"
    )
    assert invalid == 0
    names = {
        r["indexname"]
        for r in await conn.fetch(
            "SELECT indexname FROM pg_indexes WHERE tablename='sessions' AND schemaname='identity'"
        )
    }
    assert {
        "ux_sessions_refresh_token_hash",
        "ix_sessions_family_id",
        "ux_sessions_one_active_per_family",
    } <= names


async def test_existing_active_tokens_stay_usable_and_old_code_can_still_insert(database) -> None:
    name, conn = database
    await _seed_sessions(conn, active=3, revoked=0)
    assert _alembic(name, "upgrade", "0016").returncode == 0

    found = await conn.fetchval(
        "SELECT count(*) FROM identity.sessions WHERE refresh_token_hash = 'hash-1' AND revoked_at IS NULL"
    )
    await conn.execute("SET session_replication_role = replica")
    await conn.execute(
        "INSERT INTO identity.sessions (id, user_id, refresh_token_hash, device_info, ip_address, remember_me, "
        "created_at, expires_at) VALUES (gen_random_uuid(), gen_random_uuid(), 'old-code', '{}'::jsonb, '10.0.0.2', "
        "false, now(), now() + interval '1 hour')"
    )

    assert found == 1
    assert await conn.fetchval(
        "SELECT family_id IS NOT NULL FROM identity.sessions WHERE refresh_token_hash='old-code'"
    )


async def test_downgrade_removes_only_the_new_structures_and_keeps_every_session(database) -> None:
    name, conn = database
    await _seed_sessions(conn, active=4, revoked=6)
    assert _alembic(name, "upgrade", "0016").returncode == 0

    result = _alembic(name, "downgrade", "0015")

    assert result.returncode == 0, result.stderr[-1500:]
    assert not ({"family_id", "rotated_at"} & await _columns(conn))
    assert await conn.fetchval("SELECT count(*) FROM identity.sessions") == 10
    assert (
        await conn.fetchval("SELECT count(*) FROM identity.sessions WHERE revoked_at IS NULL") == 4
    )
    leftovers = await conn.fetchval(
        "SELECT count(*) FROM pg_indexes WHERE tablename='sessions' AND schemaname='identity' "
        "AND indexname IN ('ux_sessions_refresh_token_hash','ix_sessions_family_id','ux_sessions_one_active_per_family')"
    )
    assert leftovers == 0


async def test_upgrade_downgrade_upgrade_round_trip(database) -> None:
    name, conn = database
    await _seed_sessions(conn, active=2, revoked=2)

    for step in (("upgrade", "0016"), ("downgrade", "0015"), ("upgrade", "0016")):
        assert _alembic(name, *step).returncode == 0

    assert await conn.fetchval("SELECT count(*) FROM identity.sessions WHERE family_id = id") == 4


async def test_upgrade_refuses_duplicate_refresh_token_hashes_without_changing_anything(
    database,
) -> None:
    name, conn = database
    await _seed_sessions(conn, active=3, revoked=0, duplicate_hash=True)

    result = _alembic(name, "upgrade", "0016")

    assert result.returncode != 0
    assert "duplicate refresh_token_hash" in (result.stderr + result.stdout)
    assert not ({"family_id", "rotated_at"} & await _columns(conn))
    assert await conn.fetchval("SELECT version_num FROM identity.alembic_version") == "0015"


# --- review additions: recovery, partial progress, offline script, nothing lost --------------


async def _sessions_snapshot(conn) -> list[tuple]:
    rows = await conn.fetch(
        "SELECT id, user_id, refresh_token_hash, expires_at, revoked_at FROM identity.sessions ORDER BY id"
    )
    return [tuple(r) for r in rows]


async def _invalid_indexes(conn) -> list[str]:
    rows = await conn.fetch(
        "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'identity' AND NOT i.indisvalid"
    )
    return [r["relname"] for r in rows]


async def test_upgrade_recovers_from_an_invalid_index_left_by_a_failed_concurrent_build(
    database,
) -> None:
    """A failed CREATE INDEX CONCURRENTLY leaves an INVALID index behind. Re-running the migration must
    drop it (outside any transaction block / function: PostgreSQL forbids otherwise) and rebuild it."""
    name, conn = database
    await _seed_sessions(conn, active=3, revoked=2, duplicate_hash=True)
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "CREATE UNIQUE INDEX CONCURRENTLY ux_sessions_refresh_token_hash ON identity.sessions (refresh_token_hash)"
        )
    assert await _invalid_indexes(conn) == [
        "ux_sessions_refresh_token_hash"
    ]  # the failure left its debris
    await conn.execute(
        "DELETE FROM identity.sessions WHERE id = (SELECT id FROM identity.sessions WHERE refresh_token_hash = 'hash-0' ORDER BY id LIMIT 1 OFFSET 1)"
    )
    before = await _sessions_snapshot(conn)

    result = _alembic(name, "upgrade", "0016")

    assert result.returncode == 0, result.stderr[-1500:]
    assert await _invalid_indexes(conn) == []
    assert await conn.fetchval(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = 'ux_sessions_refresh_token_hash'"
    )
    assert await _sessions_snapshot(conn) == before


async def test_rerunning_after_a_partially_applied_upgrade_completes_it(database) -> None:
    """Everything up to the indexes was applied (columns, default, backfill, indexes), then the run died
    before the constraints and before alembic recorded 0016. A second run must simply finish the job."""
    name, conn = database
    await _seed_sessions(conn, active=4, revoked=4)
    await conn.execute("ALTER TABLE identity.sessions ADD COLUMN family_id uuid")
    await conn.execute("ALTER TABLE identity.sessions ADD COLUMN rotated_at timestamptz")
    await conn.execute(
        "ALTER TABLE identity.sessions ALTER COLUMN family_id SET DEFAULT gen_random_uuid()"
    )
    await conn.execute("UPDATE identity.sessions SET family_id = id")
    await conn.execute(
        "CREATE UNIQUE INDEX CONCURRENTLY ux_sessions_refresh_token_hash ON identity.sessions (refresh_token_hash)"
    )
    await conn.execute(
        "CREATE INDEX CONCURRENTLY ix_sessions_family_id ON identity.sessions (family_id)"
    )
    before = await _sessions_snapshot(conn)

    result = _alembic(name, "upgrade", "0016")

    assert result.returncode == 0, result.stderr[-1500:]
    assert (
        await conn.fetchval(
            "SELECT is_nullable FROM information_schema.columns WHERE table_schema='identity' AND table_name='sessions' AND column_name='family_id'"
        )
        == "NO"
    )
    assert (
        await conn.fetchval(
            "SELECT count(*) FROM pg_constraint WHERE conname = 'ck_sessions_rotated_implies_revoked'"
        )
        == 1
    )
    assert await _invalid_indexes(conn) == []
    assert await _sessions_snapshot(conn) == before


async def test_the_offline_sql_script_is_valid_and_reaches_the_same_end_state(database) -> None:
    name, conn = database
    await _seed_sessions(conn, active=3, revoked=3)
    before = await _sessions_snapshot(conn)
    script = _alembic(name, "upgrade", "0015:0016", "--sql")
    assert script.returncode == 0, script.stderr[-1500:]

    await conn.execute(script.stdout)  # executes the generated script, exactly as `psql -f` would

    assert await conn.fetchval("SELECT version_num FROM identity.alembic_version") == "0016"
    assert {"family_id", "rotated_at"} <= await _columns(conn)
    assert (
        await conn.fetchval(
            "SELECT count(*) FROM identity.sessions WHERE family_id IS DISTINCT FROM id"
        )
        == 0
    )
    assert await _invalid_indexes(conn) == []
    assert await _sessions_snapshot(conn) == before


async def test_no_session_or_refresh_token_is_lost_or_altered_across_upgrade_downgrade_upgrade(
    database,
) -> None:
    name, conn = database
    await _seed_sessions(conn, active=6, revoked=9)
    original = await _sessions_snapshot(conn)
    active_tokens = {
        r["refresh_token_hash"]
        for r in await conn.fetch(
            "SELECT refresh_token_hash FROM identity.sessions WHERE revoked_at IS NULL"
        )
    }

    for step in (("upgrade", "0016"), ("downgrade", "0015"), ("upgrade", "0016")):
        assert _alembic(name, *step).returncode == 0
        assert await _sessions_snapshot(conn) == original
        live = {
            r["refresh_token_hash"]
            for r in await conn.fetch(
                "SELECT refresh_token_hash FROM identity.sessions WHERE revoked_at IS NULL"
            )
        }
        assert live == active_tokens  # every refresh token that worked before still works


# --- lock behaviour (review finding C3) -------------------------------------------------------

_SEED_ROWS = 300_000
# Statements that scan or rewrite the whole table. None of them may ever run while the
# migration holds ACCESS EXCLUSIVE on identity.sessions, because that lock blocks plain reads,
# and every authenticated API request reads its session row.
_SCANNING = ("VALIDATE CONSTRAINT", "CREATE INDEX", "CREATE UNIQUE INDEX", "UPDATE IDENTITY.SESSIONS")


async def _seed_bulk_sessions(conn, rows: int) -> None:
    try:
        await conn.execute("SET session_replication_role = replica")
    except Exception:
        pytest.skip("the test database user cannot bypass foreign keys")
    await conn.execute(
        "INSERT INTO identity.sessions (id, user_id, refresh_token_hash, device_info, ip_address, remember_me, "
        "created_at, expires_at, revoked_at) "
        "SELECT gen_random_uuid(), gen_random_uuid(), 'bulk-' || g, '{}'::jsonb, '10.0.0.1', false, now(), "
        "now() + interval '12 hours', CASE WHEN g % 3 = 0 THEN now() END "
        f"FROM generate_series(1, {rows}) g"
    )
    await conn.execute("SET session_replication_role = origin")
    await conn.execute("ANALYZE identity.sessions")


async def test_upgrade_never_scans_sessions_while_holding_an_access_exclusive_lock(database) -> None:
    import asyncio
    import time

    name, conn = database
    await _seed_bulk_sessions(conn, _SEED_ROWS)
    probe_id = await conn.fetchval("SELECT id FROM identity.sessions LIMIT 1")
    monitor = await asyncpg.connect(_dsn(name))
    reader = await asyncpg.connect(_dsn(name))
    env = {
        **os.environ,
        "DATABASE_URL": _URL.set(database=name).render_as_string(hide_password=False),
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", "upgrade", "0016",
        cwd=PLATFORM_ROOT, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    violations: list[str] = []
    worst_read = 0.0

    async def watch_locks() -> None:
        while process.returncode is None:
            rows = await monitor.fetch(
                "SELECT a.query FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
                "JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_stat_activity a ON a.pid = l.pid "
                "WHERE n.nspname = 'identity' AND c.relname = 'sessions' "
                "AND l.mode = 'AccessExclusiveLock' AND l.granted AND a.pid <> pg_backend_pid()"
            )
            for row in rows:
                query = " ".join((row["query"] or "").upper().split())
                if any(marker in query for marker in _SCANNING) or (
                    "ADD CONSTRAINT" in query and "NOT VALID" not in query
                ):
                    violations.append(query[:160])
            await asyncio.sleep(0)

    async def read_sessions() -> None:
        nonlocal worst_read
        while process.returncode is None:
            started = time.monotonic()
            await reader.fetchval("SELECT 1 FROM identity.sessions WHERE id = $1", probe_id)
            worst_read = max(worst_read, time.monotonic() - started)
            await asyncio.sleep(0.005)

    watchers = [asyncio.create_task(watch_locks()), asyncio.create_task(read_sessions())]
    _, stderr = await asyncio.wait_for(process.communicate(), 240)
    await asyncio.gather(*watchers)
    await monitor.close()
    await reader.close()

    assert process.returncode == 0, stderr.decode()[-1500:]
    assert not violations, f"table scan under ACCESS EXCLUSIVE: {sorted(set(violations))}"
    # Brief metadata locks only: a plain read of one session is never held up for long.
    assert worst_read < 1.0, f"a session read was blocked for {worst_read:.2f}s"
    assert await conn.fetchval("SELECT count(*) FROM identity.sessions") == _SEED_ROWS
    assert await conn.fetchval("SELECT count(*) FROM identity.sessions WHERE family_id IS DISTINCT FROM id") == 0


async def test_a_long_transaction_does_not_make_reads_queue_behind_the_migration(database) -> None:
    """An ALTER waiting for ACCESS EXCLUSIVE sits in the lock queue, and every later query on
    the table queues behind it. With lock_timeout the migration gives up and retries instead,
    so reads are held up for at most about one lock_timeout, however long the blocker runs."""
    import asyncio
    import time

    name, conn = database
    await _seed_sessions(conn, active=3, revoked=3)
    probe_id = await conn.fetchval("SELECT id FROM identity.sessions LIMIT 1")
    blocker = await asyncpg.connect(_dsn(name))
    reader = await asyncpg.connect(_dsn(name))
    # Bound every probe read, so a queued read is measured instead of hanging the test.
    await reader.execute("SET lock_timeout = '2500ms'")
    blocker_tx = blocker.transaction()
    await blocker_tx.start()
    await blocker.fetchval("SELECT count(*) FROM identity.sessions")  # holds ACCESS SHARE

    env = {**os.environ, "DATABASE_URL": _URL.set(database=name).render_as_string(hide_password=False)}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", "upgrade", "0016",
        cwd=PLATFORM_ROOT, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    worst_read = 0.0
    deadline = time.monotonic() + 4.0  # the blocker stays open for 4 seconds
    while time.monotonic() < deadline:
        started = time.monotonic()
        with contextlib.suppress(asyncpg.LockNotAvailableError):  # queued for the whole bound
            await reader.fetchval("SELECT 1 FROM identity.sessions WHERE id = $1", probe_id)
        worst_read = max(worst_read, time.monotonic() - started)
        await asyncio.sleep(0.02)
    await blocker_tx.rollback()
    _, stderr = await asyncio.wait_for(process.communicate(), 240)
    await blocker.close()
    await reader.close()

    assert process.returncode == 0, stderr.decode()[-1500:]
    assert worst_read < 1.6, f"reads queued behind the migration for {worst_read:.2f}s"
    assert await conn.fetchval("SELECT version_num FROM identity.alembic_version") == "0016"
