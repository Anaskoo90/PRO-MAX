"""index for the expired-session cleanup: family roots by age

The cleanup job (app/identity/application/session_cleanup.py) looks for family roots
(id = family_id) older than the absolute lifetime plus retention, oldest first. Without
this partial index that is a scan of the whole sessions table on every batch.
Built CONCURRENTLY (no write blocking); a previously failed build's INVALID index is
dropped first. SQL-script mode emits a plain CREATE INDEX.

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


def downgrade() -> None:
    if op.get_context().as_sql:
        op.execute(f"DROP INDEX IF EXISTS identity.{_INDEX}")
        return
    with op.get_context().autocommit_block():
        op.get_bind().execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS identity.{_INDEX}"))
