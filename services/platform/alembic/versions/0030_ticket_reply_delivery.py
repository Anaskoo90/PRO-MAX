"""Website replies delivered to Discord by the bot.

A public reply written on the website is stored with delivery_status 'pending'; the bot leases
it (delivery_lease_until, delivery_attempts), posts it in the ticket channel and marks it 'sent'
with the Discord message ID, or it ends 'failed'. Existing messages keep NULL (not a website
reply waiting for delivery).

Revision ID: 0030
Revises: 0029
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

_SCHEMA = "ticket_system"


def upgrade() -> None:
    op.add_column("ticket_messages", sa.Column("delivery_status", sa.String(16), nullable=True), schema=_SCHEMA)
    op.add_column(
        "ticket_messages",
        sa.Column("delivery_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        schema=_SCHEMA,
    )
    op.add_column(
        "ticket_messages", sa.Column("delivery_lease_until", sa.DateTime(timezone=True), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        "ticket_messages", sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True), schema=_SCHEMA
    )
    op.create_check_constraint(
        "ck_ticket_messages_delivery_status",
        "ticket_messages",
        "delivery_status IS NULL OR delivery_status IN ('pending', 'sent', 'failed')",
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_messages_pending_delivery",
        "ticket_messages",
        ["created_at"],
        schema=_SCHEMA,
        postgresql_where=sa.text("delivery_status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("ix_ticket_messages_pending_delivery", table_name="ticket_messages", schema=_SCHEMA)
    op.drop_constraint("ck_ticket_messages_delivery_status", "ticket_messages", schema=_SCHEMA)
    for column in ("delivered_at", "delivery_lease_until", "delivery_attempts", "delivery_status"):
        op.drop_column("ticket_messages", column, schema=_SCHEMA)
