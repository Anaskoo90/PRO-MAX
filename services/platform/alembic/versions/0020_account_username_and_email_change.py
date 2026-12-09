"""self-service account changes: optional username, pending email changes

* identity.users.username - optional handle, unique per organization
  case-insensitively via the partial unique index ux_users_org_username on
  (org_id, lower(username)) WHERE username IS NOT NULL AND deleted_at IS NULL.
  Existing users keep NULL, so no existing row can violate it.
* identity.email_change_requests - a pending email change: the new address and
  the hash of a single-use token sent to it. The account's email changes only
  when the token comes back.

The column and the table are created in the revision's transaction (catalog-only
for the column: nullable, no default). The index is built CONCURRENTLY (no write
blocking on a large users table); a previously failed build's INVALID index is
dropped first, and the result is verified before the revision is stamped.
SQL-script mode emits a plain CREATE UNIQUE INDEX. The downgrade runs inside the
revision's own transaction, so it is atomic with the version stamp.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ux_users_org_username"
_DEFINITION = (
    f"{_INDEX} ON identity.users (org_id, lower(username)) "
    "WHERE username IS NOT NULL AND deleted_at IS NULL"
)


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("users", sa.Column("username", sa.String(), nullable=True), schema="identity")
    op.create_table(
        "email_change_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("new_email", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema="identity",
    )
    op.create_index(
        "ix_email_change_requests_user_id", "email_change_requests", ["user_id"], schema="identity"
    )

    if op.get_context().as_sql:
        op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {_DEFINITION}")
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
        connection.execute(sa.text(f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {_DEFINITION}"))
    # Verify before this revision's stamp commits (IF NOT EXISTS skips a name that is
    # already taken; a failed concurrent build leaves an INVALID index).
    valid = connection.execute(
        sa.text(
            "SELECT i.indisvalid AND i.indisready AND i.indisunique FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND i.indrelid = to_regclass('identity.users')"
        ),
        {"name": _INDEX},
    ).scalar()
    if not valid:
        raise RuntimeError(
            f"migration 0020 could not build {_INDEX} (an existing object may occupy the name). "
            "Nothing was recorded as applied; fix the cause and run the upgrade again."
        )


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"DROP INDEX IF EXISTS identity.{_INDEX}")
    op.drop_index(
        "ix_email_change_requests_user_id", table_name="email_change_requests", schema="identity"
    )
    op.drop_table("email_change_requests", schema="identity")
    op.drop_column("users", "username", schema="identity")
