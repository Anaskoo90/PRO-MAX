"""Ticket panels the bot posted, so the setup guide knows the panel is published.

Revision ID: 0036
Revises: 0035
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ticket_panels",
        sa.Column("discord_message_id", sa.String(32), primary_key=True),
        sa.Column("org_id", UUID(as_uuid=True), nullable=False),
        sa.Column("discord_guild_id", sa.String(32), nullable=False),
        sa.Column("discord_channel_id", sa.String(32), nullable=False),
        sa.Column("posted_by_discord_user_id", sa.String(32), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=False),
        schema="ticket_system",
    )
    op.create_index("ix_ticket_panels_org", "ticket_panels", ["org_id", "posted_at"], schema="ticket_system")


def downgrade() -> None:
    op.drop_index("ix_ticket_panels_org", table_name="ticket_panels", schema="ticket_system")
    op.drop_table("ticket_panels", schema="ticket_system")
