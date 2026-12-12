"""staff shifts and leave requests

* ticket_system.shifts - a weekly schedule: one row per member, weekday (0 Monday - 6
  Sunday) and "HH:MM" start and end times (end after start, same day).
* ticket_system.leave_requests - whole-day leave (start and end dates, inclusive), a
  reason, and its status (pending / approved / rejected / cancelled) with who decided.

New tables, created and dropped inside the revision's transaction.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_TS = sa.TIMESTAMP(timezone=True)
_S = "ticket_system"


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "shifts",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("weekday", sa.Integer(), nullable=False),
        sa.Column("start_time", sa.String(5), nullable=False),
        sa.Column("end_time", sa.String(5), nullable=False),
        sa.Column("created_by_user_id", _UUID, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_shifts_weekday"),
        sa.CheckConstraint("end_time > start_time", name="ck_shifts_order"),
        schema=_S,
    )
    op.create_index("ix_shifts_org_id", "shifts", ["org_id"], schema=_S)
    op.create_table(
        "leave_requests",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("decided_by_user_id", _UUID, nullable=True),
        sa.Column("decided_at", _TS, nullable=True),
        sa.CheckConstraint("status IN ('pending','approved','rejected','cancelled')", name="ck_leave_requests_status"),
        sa.CheckConstraint("end_date >= start_date", name="ck_leave_requests_dates"),
        schema=_S,
    )
    op.create_index("ix_leave_requests_org_id_start_date", "leave_requests", ["org_id", "start_date"], schema=_S)


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_leave_requests_org_id_start_date", table_name="leave_requests", schema=_S)
    op.drop_table("leave_requests", schema=_S)
    op.drop_index("ix_shifts_org_id", table_name="shifts", schema=_S)
    op.drop_table("shifts", schema=_S)
