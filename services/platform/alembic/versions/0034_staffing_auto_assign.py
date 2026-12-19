"""Per-organization switch for handing tickets over at shift end and sharing them out.

Revision ID: 0034
Revises: 0033
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "staffing_settings",
        sa.Column("org_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("auto_assign", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("updated_by_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        schema="ticket_system",
    )


def downgrade() -> None:
    op.drop_table("staffing_settings", schema="ticket_system")
