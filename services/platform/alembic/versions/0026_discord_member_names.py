"""discord member names

* ticket_system.discord_member_names - the display name the bot last saw for a Discord user,
  per organization, so the site can show names instead of Discord user IDs.

A new table, created and dropped inside the revision's transaction.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "discord_member_names",
        sa.Column("org_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("discord_user_id", sa.String(64), primary_key=True),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        schema="ticket_system",
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table("discord_member_names", schema="ticket_system")
