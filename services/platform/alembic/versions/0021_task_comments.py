"""task comments

* tasks.task_comments - a team's comments on a task: author, plain-text body (at most 5000
  characters), created/edited times, and a soft-delete time (the body is cleared on delete,
  the row stays for the audit trail). Read per task in creation order (index on
  task_id, created_at).

A new, empty table: created and dropped inside the revision's transaction.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "task_comments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tasks.tasks_table.id"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("author_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("edited_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint("char_length(body) <= 5000", name="ck_task_comments_body_length"),
        schema="tasks",
    )
    op.create_index(
        "ix_task_comments_task_id_created_at", "task_comments", ["task_id", "created_at"], schema="tasks"
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_task_comments_task_id_created_at", table_name="task_comments", schema="tasks")
    op.drop_table("task_comments", schema="tasks")
