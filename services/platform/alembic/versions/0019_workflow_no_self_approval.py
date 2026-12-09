# ruff: noqa: E501  -- long SQL string literals read better unwrapped
"""workflow approvals: the requester can never be the approver

Review finding M4. A member who requested an approval could approve it themselves, so an
approval gate meant to require a second person could be satisfied by one. The domain now
refuses it (SelfApprovalNotAllowedError); this CHECK makes the database refuse it too,
whatever code path writes the row:

    CHECK (status <> 'approved' OR decided_by IS DISTINCT FROM requested_by)

Self-approvals recorded before this migration are not rewritten (decisions are final, see
0017). The CHECK is added NOT VALID - PostgreSQL then enforces it for every new or updated
row - and validated in its own transaction when no historical self-approval exists. If some
exist, it stays NOT VALID (still enforced for all writes) and the count is reported so they
can be reviewed; the schema invariant check accepts that state for this one constraint.

Locking: ADD CONSTRAINT ... NOT VALID is catalog-only (brief ACCESS EXCLUSIVE, lock_timeout);
VALIDATE takes SHARE UPDATE EXCLUSIVE (reads and writes continue). Downgrade drops it in the
revision's own transaction.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "workflow_engine.workflow_approval_requests"
_CHECK = "ck_workflow_approval_requests_no_self_approval"
_CHECK_SQL = "status <> 'approved' OR decided_by IS DISTINCT FROM requested_by"


def upgrade() -> None:
    if op.get_context().as_sql:
        op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} CHECK ({_CHECK_SQL}) NOT VALID")
        return
    connection = op.get_bind()
    exists = connection.execute(
        sa.text(f"SELECT 1 FROM pg_constraint WHERE conrelid = '{_TABLE}'::regclass AND conname = :n"),
        {"n": _CHECK},
    ).first()
    if not exists:
        op.execute("SET LOCAL lock_timeout = '1s'")
        op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} CHECK ({_CHECK_SQL}) NOT VALID")
    historical = connection.execute(
        sa.text(f"SELECT count(*) FROM {_TABLE} WHERE NOT ({_CHECK_SQL})")
    ).scalar_one()
    if historical:
        print(  # alembic output; nothing secret, a count only
            f"0019: {historical} approval request(s) were approved by their own requester before this "
            f"migration. {_CHECK} is enforced for every new decision but left NOT VALID; review them."
        )
        return
    with op.get_context().autocommit_block():
        connection.execute(sa.text(f"ALTER TABLE {_TABLE} VALIDATE CONSTRAINT {_CHECK}"))


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CHECK}")
