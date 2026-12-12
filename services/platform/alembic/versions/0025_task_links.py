"""task links to orders and tickets

* tasks.task_links - a task's link to an order or a ticket of the same organization (kind
  'order' or 'ticket', and the target's id; no cross-schema foreign key: the ticket system
  is another bounded context). One link per (task, kind, target).

A new table, created and dropped inside the revision's transaction.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "task_links",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("task_id", _UUID, sa.ForeignKey("tasks.tasks_table.id"), nullable=False),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("target_id", _UUID, nullable=False),
        sa.Column("created_by_user_id", _UUID, nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", "kind", "target_id", name="uq_task_links_task_kind_target"),
        sa.CheckConstraint("kind IN ('order','ticket')", name="ck_task_links_kind"),
        schema="tasks",
    )
    op.create_index("ix_task_links_org_kind_target", "task_links", ["org_id", "kind", "target_id"], schema="tasks")


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_task_links_org_kind_target", table_name="task_links", schema="tasks")
    op.drop_table("task_links", schema="tasks")
