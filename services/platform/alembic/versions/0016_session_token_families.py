# ruff: noqa: E501  -- long SQL string literals read better unwrapped
"""session token families: family_id, rotated_at and the DB-enforced invariants

Refresh-token rotation needs to know which sessions descend from the same login
(`family_id`) and which ones ended because they were *rotated* rather than logged
out or revoked (`rotated_at`), so that presenting an already rotated token can be
recognised as a replay and the whole family revoked. The database enforces the
invariants, so an application bug cannot fork a family or reuse a token hash:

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

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BACKFILL_BATCH = 20_000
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


def upgrade() -> None:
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

    # 1. Metadata-only changes.
    op.execute("ALTER TABLE identity.sessions ADD COLUMN IF NOT EXISTS family_id uuid")
    op.execute("ALTER TABLE identity.sessions ADD COLUMN IF NOT EXISTS rotated_at timestamptz")
    op.execute("ALTER TABLE identity.sessions ALTER COLUMN family_id SET DEFAULT gen_random_uuid()")

    # 2. Backfill in batches and build the indexes without blocking writers (autocommit).
    with op.get_context().autocommit_block():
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
        # A previously failed CONCURRENTLY build leaves an INVALID index behind, and
        # CREATE INDEX ... IF NOT EXISTS would silently keep it. Drop it first. DROP INDEX
        # CONCURRENTLY is refused inside a transaction block *and inside a function/DO block*,
        # so it is issued as its own statement here (we are in the autocommit block).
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

    # 3. NOT NULL without a long exclusive scan: validated CHECK first, then SET NOT NULL, then drop the CHECK.
    if not _constraint_exists(connection, "ck_sessions_family_id_present"):
        op.execute(
            "ALTER TABLE identity.sessions ADD CONSTRAINT ck_sessions_family_id_present "
            "CHECK (family_id IS NOT NULL) NOT VALID"
        )
    op.execute("ALTER TABLE identity.sessions VALIDATE CONSTRAINT ck_sessions_family_id_present")
    op.execute("ALTER TABLE identity.sessions ALTER COLUMN family_id SET NOT NULL")
    op.execute(
        "ALTER TABLE identity.sessions DROP CONSTRAINT IF EXISTS ck_sessions_family_id_present"
    )

    if not _constraint_exists(connection, "ck_sessions_rotated_implies_revoked"):
        op.execute(
            "ALTER TABLE identity.sessions ADD CONSTRAINT ck_sessions_rotated_implies_revoked "
            "CHECK (rotated_at IS NULL OR revoked_at IS NOT NULL)"
        )


def downgrade() -> None:
    # Only derived metadata is lost; no session and no token is touched.
    op.execute(
        "ALTER TABLE identity.sessions DROP CONSTRAINT IF EXISTS ck_sessions_rotated_implies_revoked"
    )
    if op.get_context().as_sql:  # SQL-script mode: plain statements (see _upgrade_offline)
        for index in reversed(_INDEXES):
            op.execute(f"DROP INDEX IF EXISTS identity.{index}")
    else:
        with op.get_context().autocommit_block():
            for index in reversed(_INDEXES):
                op.get_bind().execute(
                    sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS identity.{index}")
                )
    op.execute("ALTER TABLE identity.sessions DROP COLUMN IF EXISTS rotated_at")
    op.execute("ALTER TABLE identity.sessions DROP COLUMN IF EXISTS family_id")
