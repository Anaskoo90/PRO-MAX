"""orders

* ticket_system.orders - what a store sold, usually tied to a ticket: product or service,
  price (numeric(12,2), >= 0) and currency (three capital letters), payment status (recorded
  only: pending / received / refunded), fulfilment status (new / in_progress / delivered /
  cancelled), assignee, notes. Numbered per organization (unique org_id, order_number).
  Deleting a ticket keeps its orders (ticket_id SET NULL).
* ticket_system.order_number_sequences - one row per organization for atomic numbering.

New, empty tables: created and dropped inside the revision's transaction.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_TS = sa.TIMESTAMP(timezone=True)


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "order_number_sequences",
        sa.Column("org_id", _UUID, primary_key=True),
        sa.Column("next_number", sa.Integer(), nullable=False),
        schema="ticket_system",
    )
    op.create_table(
        "orders",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("order_number", sa.Integer(), nullable=False),
        sa.Column("ticket_id", _UUID, sa.ForeignKey("ticket_system.tickets.id", ondelete="SET NULL"), nullable=True),
        sa.Column("customer_discord_user_id", sa.String(), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("payment_status", sa.String(), nullable=False),
        sa.Column("fulfillment_status", sa.String(), nullable=False),
        sa.Column("assignee_user_id", _UUID, nullable=True),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by_user_id", _UUID, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.UniqueConstraint("org_id", "order_number", name="uq_orders_org_id_order_number"),
        sa.CheckConstraint("payment_status IN ('pending','received','refunded')", name="ck_orders_payment_status"),
        sa.CheckConstraint(
            "fulfillment_status IN ('new','in_progress','delivered','cancelled')", name="ck_orders_fulfillment_status"
        ),
        sa.CheckConstraint("amount >= 0", name="ck_orders_amount_non_negative"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_orders_currency"),
        schema="ticket_system",
    )
    op.create_index("ix_orders_org_id_created_at", "orders", ["org_id", "created_at"], schema="ticket_system")
    op.create_index("ix_orders_ticket_id", "orders", ["ticket_id"], schema="ticket_system")


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_orders_ticket_id", table_name="orders", schema="ticket_system")
    op.drop_index("ix_orders_org_id_created_at", table_name="orders", schema="ticket_system")
    op.drop_table("orders", schema="ticket_system")
    op.drop_table("order_number_sequences", schema="ticket_system")
