"""shift time zone

ticket_system.shifts.timezone: the IANA time zone the shift's times are written in (the time
zone of whoever entered it), so the web app and the Discord bot agree on who is on shift.
Existing shifts get 'UTC', which is how the bot already read them.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "shifts",
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        schema="ticket_system",
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("shifts", "timezone", schema="ticket_system")
