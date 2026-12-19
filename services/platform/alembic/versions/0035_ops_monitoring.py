"""Bot heartbeats and owners' alerts (bot down, replies stuck).

Revision ID: 0035
Revises: 0034
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

_S = "ticket_system"


def upgrade() -> None:
    op.create_table(
        "bot_heartbeats",
        sa.Column("discord_guild_id", sa.String(32), primary_key=True),
        sa.Column("org_id", UUID(as_uuid=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        schema=_S,
    )
    op.create_index("ix_bot_heartbeats_org", "bot_heartbeats", ["org_id"], schema=_S)
    op.create_table(
        "ops_alerts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('bot_down','replies_stuck')", name="ck_ops_alerts_kind"),
        schema=_S,
    )
    op.create_index(
        "uq_ops_alerts_open", "ops_alerts", ["org_id", "kind"], unique=True, schema=_S,
        postgresql_where=sa.text("closed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_ops_alerts_open", table_name="ops_alerts", schema=_S)
    op.drop_table("ops_alerts", schema=_S)
    op.drop_index("ix_bot_heartbeats_org", table_name="bot_heartbeats", schema=_S)
    op.drop_table("bot_heartbeats", schema=_S)
