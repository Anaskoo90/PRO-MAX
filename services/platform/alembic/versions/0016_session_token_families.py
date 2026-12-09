# ruff: noqa: E501  -- long SQL string literals read better unwrapped
"""session token families: family_id, rotated_at and the DB-enforced invariants

Refresh-token rotation needs to know which sessions descend from the same login
(`family_id`) and which ones ended because they were *rotated* rather than logged
out or revoked (`rotated_at`), so that presenting an already rotated token can be
recognised as a replay and the whole family revoked. The database enforces the
invariants, so an application bug cannot fork a family or reuse a token hash
(the locking strategy is described in upgrade()):

* UNIQUE (refresh_token_hash)                     - a token hash identifies one session
* UNIQUE (family_id) WHERE revoked_at IS NULL     - at most one live session per family
* CHECK (rotated_at IS NULL OR revoked_at IS NOT NULL)

Online-safe expand step (old application code keeps working while and after it runs):
the columns are added nullable, `family_id` gets a server default so code that predates
the column keeps inserting valid rows, existing rows are backfilled in batches
(`family_id = id`: every existing session is its own family), NOT NULL is enforced via a
validated CHECK (no long table scan under an exclusive lock) and the indexes are built
CONCURRENTLY. Every step is idempotent so a failed run can simply be repeated.

Existing sessions stay valid. Sessions that were rotated before this migration cannot be
reconstructed (nothing linked them), so they keep rotated_at = NULL: their tokens are
refused as before but do not trigger family revocation.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-24
"""

from __future__ import annotations

import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BACKFILL_BATCH = 20_000
_LOCK_TIMEOUT = "1s"
_LOCK_RETRIES = 15
_INDEXES = (
    "ux_sessions_refresh_token_hash",
    "ix_sessions_family_id",
    "ux_sessions_one_active_per_family",
)


def _constraint_exists(connection, name: str) -> bool:
    return bool(
        connection.execute(
            sa.text(
                "SELECT 1 FROM pg_constraint WHERE conrelid = 'identity.sessions'::regclass AND conname = :name"
            ),
            {"name": name},
        ).first()
    )


def _upgrade_offline() -> None:
    """SQL-script mode (`alembic upgrade --sql`) cannot run queries, loops or autocommit blocks: emit
    the same end state as plain statements inside the script's transaction. Large production tables
    should be migrated online (the normal path), which backfills in batches and builds the indexes
    CONCURRENTLY."""
    op.execute("ALTER TABLE identity.sessions ADD COLUMN IF NOT EXISTS family_id uuid")
    op.execute("ALTER TABLE identity.sessions ADD COLUMN IF NOT EXISTS rotated_at timestamptz")
    op.execute("ALTER TABLE identity.sessions ALTER COLUMN family_id SET DEFAULT gen_random_uuid()")
    op.execute("UPDATE identity.sessions SET family_id = id WHERE family_id IS NULL")
    op.execute("ALTER TABLE identity.sessions ALTER COLUMN family_id SET NOT NULL")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_sessions_refresh_token_hash ON identity.sessions (refresh_token_hash)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_sessions_family_id ON identity.sessions (family_id)")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_sessions_one_active_per_family "
        "ON identity.sessions (family_id) WHERE revoked_at IS NULL"
    )
    op.execute(
        "ALTER TABLE identity.sessions ADD CONSTRAINT ck_sessions_rotated_implies_revoked "
        "CHECK (rotated_at IS NULL OR revoked_at IS NOT NULL)"
    )


def _is_lock_timeout(error: Exception) -> bool:
    orig = getattr(error, "orig", error)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code == "55P03" or "LockNotAvailable" in type(orig).__name__ or "lock timeout" in str(error)


def _ddl(connection, statement: str) -> None:
    """Run one short-lock DDL statement in its own transaction (we are in an autocommit block).

    Statements that need ACCESS EXCLUSIVE run under lock_timeout: instead of queueing behind a
    long-running transaction - and making every later query on identity.sessions queue behind
    *it* - the statement gives up after _LOCK_TIMEOUT and is retried with backoff.
    """
    for attempt in range(_LOCK_RETRIES):
        try:
            connection.execute(sa.text(statement))
            return
        except sa.exc.DBAPIError as error:
            if not _is_lock_timeout(error) or attempt == _LOCK_RETRIES - 1:
                raise
            time.sleep(min(0.2 * 2**attempt, 5.0))


def upgrade() -> None:
    """Locking (review finding C3). Every step runs in its own transaction, so no lock outlives
    the statement that needs it:

    * ADD COLUMN (nullable, no default), SET DEFAULT, ADD CONSTRAINT ... NOT VALID,
      SET NOT NULL (with a validated CHECK in place PostgreSQL skips the scan) and DROP
      CONSTRAINT take ACCESS EXCLUSIVE, but only for a catalog change (milliseconds), under
      lock_timeout with retries.
    * VALIDATE CONSTRAINT scans the table under SHARE UPDATE EXCLUSIVE: reads and writes go on.
    * The backfill updates in batches (row locks only); the indexes are built CONCURRENTLY.

    Unavoidable: the short ACCESS EXCLUSIVE catalog changes above. Each one waits for
    transactions already using the table to finish (bounded by lock_timeout, then retried).
    """
    if op.get_context().as_sql:
        _upgrade_offline()
        return
    connection = op.get_bind()

    # Pre-flight: refuse (changing nothing) rather than fail half way through index creation.
    duplicates = connection.execute(
        sa.text(
            "SELECT count(*) FROM (SELECT refresh_token_hash FROM identity.sessions "
            "GROUP BY refresh_token_hash HAVING count(*) > 1) d"
        )
    ).scalar_one()
    if duplicates:
        raise RuntimeError(
            f"Cannot enforce UNIQUE(refresh_token_hash): {duplicates} duplicate refresh_token_hash value(s) "
            "exist in identity.sessions. Resolve them (they should be impossible for random 384-bit tokens) "
            "and run the migration again."
        )

    with op.get_context().autocommit_block():
        connection.execute(sa.text(f"SET lock_timeout = '{_LOCK_TIMEOUT}'"))
        try:
            # 1. Catalog-only changes.
            _ddl(connection, "ALTER TABLE identity.sessions ADD COLUMN IF NOT EXISTS family_id uuid")
            _ddl(connection, "ALTER TABLE identity.sessions ADD COLUMN IF NOT EXISTS rotated_at timestamptz")
            _ddl(connection, "ALTER TABLE identity.sessions ALTER COLUMN family_id SET DEFAULT gen_random_uuid()")

            # 2. Backfill in batches: each batch is its own short transaction (row locks only).
            while True:
                updated = connection.execute(
                    sa.text(
                        "UPDATE identity.sessions SET family_id = id WHERE id IN "
                        "(SELECT id FROM identity.sessions WHERE family_id IS NULL LIMIT :batch)"
                    ),
                    {"batch": _BACKFILL_BATCH},
                ).rowcount
                if not updated:
                    break

            # 3. Indexes, CONCURRENTLY (no lock_timeout: a concurrent build waits for older
            # transactions by design, without blocking anyone; a timeout would only leave an
            # INVALID index behind). A previously failed build leaves an INVALID index, which
            # CREATE INDEX ... IF NOT EXISTS would silently keep: drop it first. DROP INDEX
            # CONCURRENTLY is refused inside a transaction block and inside a function/DO block,
            # so it is issued as its own statement.
            connection.execute(sa.text("SET lock_timeout = 0"))
            for index in _INDEXES:
                is_invalid = connection.execute(
                    sa.text(
                        "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'identity' AND c.relname = :name AND NOT i.indisvalid"
                    ),
                    {"name": index},
                ).first()
                if is_invalid:
                    connection.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS identity.{index}"))
            connection.execute(
                sa.text(
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS ux_sessions_refresh_token_hash "
                    "ON identity.sessions (refresh_token_hash)"
                )
            )
            connection.execute(
                sa.text(
                    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sessions_family_id ON identity.sessions (family_id)"
                )
            )
            connection.execute(
                sa.text(
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS ux_sessions_one_active_per_family "
                    "ON identity.sessions (family_id) WHERE revoked_at IS NULL"
                )
            )
            connection.execute(sa.text(f"SET lock_timeout = '{_LOCK_TIMEOUT}'"))

            # 4. NOT NULL without scanning under ACCESS EXCLUSIVE: a NOT VALID check (catalog
            # only), validated in its own transaction (SHARE UPDATE EXCLUSIVE: reads and writes
            # continue), then SET NOT NULL, which PostgreSQL proves from the validated check
            # without a scan, then the helper check is dropped.
            column_nullable = connection.execute(
                sa.text(
                    "SELECT is_nullable = 'YES' FROM information_schema.columns "
                    "WHERE table_schema = 'identity' AND table_name = 'sessions' AND column_name = 'family_id'"
                )
            ).scalar_one()
            if column_nullable:
                if not _constraint_exists(connection, "ck_sessions_family_id_present"):
                    _ddl(
                        connection,
                        "ALTER TABLE identity.sessions ADD CONSTRAINT ck_sessions_family_id_present "
                        "CHECK (family_id IS NOT NULL) NOT VALID",
                    )
                connection.execute(
                    sa.text("ALTER TABLE identity.sessions VALIDATE CONSTRAINT ck_sessions_family_id_present")
                )
                _ddl(connection, "ALTER TABLE identity.sessions ALTER COLUMN family_id SET NOT NULL")
            _ddl(connection, "ALTER TABLE identity.sessions DROP CONSTRAINT IF EXISTS ck_sessions_family_id_present")

            # 5. The rotation invariant, the same way: NOT VALID, then validated on its own.
            if not _constraint_exists(connection, "ck_sessions_rotated_implies_revoked"):
                _ddl(
                    connection,
                    "ALTER TABLE identity.sessions ADD CONSTRAINT ck_sessions_rotated_implies_revoked "
                    "CHECK (rotated_at IS NULL OR revoked_at IS NOT NULL) NOT VALID",
                )
            connection.execute(
                sa.text("ALTER TABLE identity.sessions VALIDATE CONSTRAINT ck_sessions_rotated_implies_revoked")
            )
        finally:
            connection.execute(sa.text("RESET lock_timeout"))

    # Review finding M1: the concurrent builds above committed on their own, and
    # CREATE INDEX ... IF NOT EXISTS silently skips a name that is already taken. Verify every
    # object this revision promises, inside the transaction that stamps the revision: on a
    # mismatch the stamp rolls back (the database stays at 0015) and the run fails loudly; a
    # rerun completes the idempotent steps.
    _assert_created(connection)


def _assert_created(connection) -> None:
    problems = []
    for index, unique in (
        ("ux_sessions_refresh_token_hash", True),
        ("ix_sessions_family_id", False),
        ("ux_sessions_one_active_per_family", True),
    ):
        row = connection.execute(
            sa.text(
                "SELECT i.indisvalid AND i.indisready, i.indisunique FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'identity' AND c.relname = :name "
                "AND i.indrelid = 'identity.sessions'::regclass"
            ),
            {"name": index},
        ).first()
        if row is None or not row[0] or (unique and not row[1]):
            problems.append(index)
    validated = connection.execute(
        sa.text(
            "SELECT convalidated FROM pg_constraint WHERE conrelid = 'identity.sessions'::regclass "
            "AND conname = 'ck_sessions_rotated_implies_revoked'"
        )
    ).scalar()
    if not validated:
        problems.append("ck_sessions_rotated_implies_revoked")
    if problems:
        raise RuntimeError(
            "migration 0016 could not create or validate: " + ", ".join(problems)
            + " (an existing object may occupy the name). Nothing was recorded as applied; "
            "fix the cause and run the upgrade again."
        )


def downgrade() -> None:
    """Review finding M1: atomic. Every statement runs in this revision's own transaction
    together with the version stamp (env.py: transaction_per_migration), so a failure at any
    point - for example DROP COLUMN blocked by a dependent view, or a lock timeout - rolls the
    whole downgrade back and the database keeps every 0016 invariant at revision 0016.

    The indexes are dropped without CONCURRENTLY for that reason: DROP INDEX CONCURRENTLY
    cannot run inside a transaction and is what made the old downgrade non-atomic. A plain
    DROP INDEX only removes catalog entries (milliseconds) and takes the same ACCESS
    EXCLUSIVE lock the DROP COLUMN statements below need anyway, so it adds no new kind of
    blocking. lock_timeout keeps the downgrade from queueing behind long transactions (and
    every later query from queueing behind it): it fails fast, rolls back, and can be rerun.
    Only derived metadata is lost; no session and no token is touched."""
    if not op.get_context().as_sql:
        op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.execute(
        "ALTER TABLE identity.sessions DROP CONSTRAINT IF EXISTS ck_sessions_rotated_implies_revoked"
    )
    op.execute("ALTER TABLE identity.sessions DROP CONSTRAINT IF EXISTS ck_sessions_family_id_present")
    for index in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS identity.{index}")
    op.execute("ALTER TABLE identity.sessions DROP COLUMN IF EXISTS rotated_at")
    op.execute("ALTER TABLE identity.sessions DROP COLUMN IF EXISTS family_id")
