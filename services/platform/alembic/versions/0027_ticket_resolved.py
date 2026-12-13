"""ticket resolved status

* ticket_system.tickets: a 'resolved' status (staff marked it solved; the channel stays
  open for the customer to confirm, then it is closed or reopened), plus resolved_at,
  resolved_by_discord_user_id, resolved_by_user_id.
* The status check and the one-active-ticket-per-channel index now count 'resolved' as
  active (its channel is still in use).

Downgrade: resolved tickets go back to claimed (if someone holds them) or open, then the
columns, check and index return to their 0026 form.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "ticket_system"


def _status_rules(statuses: str, active: str) -> None:
    op.drop_constraint("ck_tickets_status", "tickets", schema=_S, type_="check")
    op.create_check_constraint("ck_tickets_status", "tickets", f"status IN ({statuses})", schema=_S)
    op.drop_index("uq_tickets_discord_channel_id_active", table_name="tickets", schema=_S)
    op.create_index(
        "uq_tickets_discord_channel_id_active", "tickets", ["discord_channel_id"], unique=True, schema=_S,
        postgresql_where=sa.text(f"status IN ({active})"),
    )


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("tickets", sa.Column("resolved_at", sa.TIMESTAMP(timezone=True), nullable=True), schema=_S)
    op.add_column("tickets", sa.Column("resolved_by_discord_user_id", sa.String(), nullable=True), schema=_S)
    op.add_column("tickets", sa.Column("resolved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True), schema=_S)
    _status_rules("'open','claimed','resolved','closed'", "'open','claimed','resolved'")


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "UPDATE ticket_system.tickets SET status = CASE WHEN claimed_by_discord_user_id IS NOT NULL "
        "OR claimed_by_user_id IS NOT NULL THEN 'claimed' ELSE 'open' END WHERE status = 'resolved'"
    )
    _status_rules("'open','claimed','closed'", "'open','claimed'")
    op.drop_column("tickets", "resolved_by_user_id", schema=_S)
    op.drop_column("tickets", "resolved_by_discord_user_id", schema=_S)
    op.drop_column("tickets", "resolved_at", schema=_S)
