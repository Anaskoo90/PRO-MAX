"""index for the expired-session cleanup: family roots by age

The cleanup job (app/identity/application/session_cleanup.py) looks for family roots
(id = family_id) older than the absolute lifetime plus retention, oldest first. Without
this partial index that is a scan of the whole sessions table on every batch.
Built CONCURRENTLY (no write blocking); a previously failed build's INVALID index is
dropped first, and the result is verified before the revision is stamped. SQL-script mode
emits a plain CREATE INDEX. The downgrade is a plain DROP INDEX inside the revision's own
transaction, so it is atomic with the version stamp.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_sessions_family_roots_created_at"
_DEFINITION = f"{_INDEX} ON identity.sessions (created_at) WHERE id = family_id"


def upgrade() -> None:
    if op.get_context().as_sql:
        op.execute(f"CREATE INDEX IF NOT EXISTS {_DEFINITION}")
        return
    connection = op.get_bind()
    with op.get_context().autocommit_block():
        invalid = connection.execute(
            sa.text(
                "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'identity' AND c.relname = :name AND NOT i.indisvalid"
            ),
            {"name": _INDEX},
        ).first()
        if invalid:
            connection.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS identity.{_INDEX}"))
        connection.execute(sa.text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_DEFINITION}"))
    # Review finding M1: verify before this revision's stamp commits (IF NOT EXISTS skips a
    # name that is already taken; a failed concurrent build leaves an INVALID index).
    valid = connection.execute(
        sa.text(
            "SELECT i.indisvalid AND i.indisready FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'identity' "
            "AND c.relname = :name AND i.indrelid = 'identity.sessions'::regclass"
        ),
        {"name": _INDEX},
    ).scalar()
    if not valid:
        raise RuntimeError(
            f"migration 0018 could not build {_INDEX} (an existing object may occupy the name). "
            "Nothing was recorded as applied; fix the cause and run the upgrade again."
        )


def downgrade() -> None:
    # Atomic with the version stamp (review finding M1): a plain DROP INDEX inside this
    # revision's transaction (catalog-only, brief lock) instead of DROP INDEX CONCURRENTLY,
    # which would have to commit on its own.
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '1s'")
    op.execute(f"DROP INDEX IF EXISTS identity.{_INDEX}")
