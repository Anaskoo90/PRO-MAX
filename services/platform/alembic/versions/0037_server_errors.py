"""Server errors (unexpected 500s), so owners see them on the dashboard and get an alert.

Only the error's type, the route template, the method and the correlation id are kept - never
the message or the request - so nothing a customer wrote ends up here. Rows older than 30 days
are removed by the scheduled ops check.

Revision ID: 0037
Revises: 0036
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

_S = "ticket_system"


def upgrade() -> None:
    op.create_table(
        "server_errors",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", UUID(as_uuid=True), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("route", sa.String(300), nullable=False),
        sa.Column("error_type", sa.String(200), nullable=False),
        sa.Column("correlation_id", sa.String(100), nullable=True),
        schema=_S,
    )
    op.create_index("ix_server_errors_org_time", "server_errors", ["org_id", "occurred_at"], schema=_S)
    op.create_index("ix_server_errors_time", "server_errors", ["occurred_at"], schema=_S)
    op.drop_constraint("ck_ops_alerts_kind", "ops_alerts", schema=_S, type_="check")
    op.create_check_constraint(
        "ck_ops_alerts_kind", "ops_alerts", "kind IN ('bot_down','replies_stuck','server_errors')", schema=_S,
    )


def downgrade() -> None:
    op.execute("DELETE FROM ticket_system.ops_alerts WHERE kind = 'server_errors'")
    op.drop_constraint("ck_ops_alerts_kind", "ops_alerts", schema=_S, type_="check")
    op.create_check_constraint("ck_ops_alerts_kind", "ops_alerts", "kind IN ('bot_down','replies_stuck')", schema=_S)
    op.drop_index("ix_server_errors_time", table_name="server_errors", schema=_S)
    op.drop_index("ix_server_errors_org_time", table_name="server_errors", schema=_S)
    op.drop_table("server_errors", schema=_S)
