"""Index the ticket system's audit records by resource, for each ticket's activity history.

Revision ID: 0032
Revises: 0031
"""

from __future__ import annotations

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_ticket_system_audit_logs_resource",
        "audit_logs",
        ["org_id", "resource_type", "resource_id"],
        schema="ticket_system",
    )


def downgrade() -> None:
    op.drop_index("ix_ticket_system_audit_logs_resource", table_name="audit_logs", schema="ticket_system")
