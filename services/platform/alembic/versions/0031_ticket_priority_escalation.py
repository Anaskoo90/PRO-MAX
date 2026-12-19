"""Ticket priority and escalation.

priority: low / normal / high / urgent (existing tickets: normal). An escalation asks one
member to look at the ticket, with a reason, until it is marked handled.

Revision ID: 0031
Revises: 0030
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

_SCHEMA = "ticket_system"


def upgrade() -> None:
    op.add_column(
        "tickets",
        sa.Column("priority", sa.String(16), nullable=False, server_default=sa.text("'normal'")),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_tickets_priority", "tickets", "priority IN ('low','normal','high','urgent')", schema=_SCHEMA
    )
    op.add_column("tickets", sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True), schema=_SCHEMA)
    op.add_column("tickets", sa.Column("escalated_by_user_id", UUID(as_uuid=True), nullable=True), schema=_SCHEMA)
    op.add_column("tickets", sa.Column("escalated_to_user_id", UUID(as_uuid=True), nullable=True), schema=_SCHEMA)
    op.add_column("tickets", sa.Column("escalation_reason", sa.Text(), nullable=True), schema=_SCHEMA)


def downgrade() -> None:
    for column in ("escalation_reason", "escalated_to_user_id", "escalated_by_user_id", "escalated_at"):
        op.drop_column("tickets", column, schema=_SCHEMA)
    op.drop_constraint("ck_tickets_priority", "tickets", schema=_SCHEMA)
    op.drop_column("tickets", "priority", schema=_SCHEMA)
