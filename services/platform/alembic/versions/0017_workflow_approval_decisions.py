# ruff: noqa: E501  -- long SQL string literals read better unwrapped
"""workflow approval decisions: consistent and final, enforced by the database

Review finding C10. Two conflicting decisions on the same approval request could both
succeed (read, check status in Python, write without a predicate): the last writer won
and two contradictory ApprovalDecided events were emitted. The application now decides
with a conditional UPDATE (WHERE status = 'pending'); this migration makes the database
itself refuse what that rule forbids, whatever code path writes the row:

* CHECK ck_workflow_approval_requests_decision_consistent - a pending request has no
  decider; a decided one always records who decided and when;
* trigger trg_workflow_approval_decision_is_final - once a request is approved or
  rejected, its decision (status, decided_by, decided_at, reason) cannot change.

Locking: the CHECK is added NOT VALID (catalog only) and validated in its own
transaction (SHARE UPDATE EXCLUSIVE: reads and writes continue). CREATE TRIGGER takes
SHARE ROW EXCLUSIVE briefly (blocks writes to this table, not reads). Every DDL runs under
lock_timeout with retries. Pre-flight: refuses (changing nothing) if existing rows violate
the CHECK, naming how many.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-08
"""

from __future__ import annotations

import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "workflow_engine.workflow_approval_requests"
_CHECK = "ck_workflow_approval_requests_decision_consistent"
_CHECK_SQL = (
    "(status = 'pending' AND decided_by IS NULL AND decided_at IS NULL) OR "
    "(status <> 'pending' AND decided_by IS NOT NULL AND decided_at IS NOT NULL)"
)
_FUNCTION = "workflow_engine.workflow_approval_decision_is_final"
_TRIGGER = "trg_workflow_approval_decision_is_final"
_LOCK_TIMEOUT = "1s"
_LOCK_RETRIES = 15

_FUNCTION_SQL = f"""
CREATE OR REPLACE FUNCTION {_FUNCTION}() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'pending'
       AND (NEW.status, NEW.decided_by, NEW.decided_at, NEW.reason)
           IS DISTINCT FROM (OLD.status, OLD.decided_by, OLD.decided_at, OLD.reason) THEN
        RAISE EXCEPTION 'workflow approval request % is already %: the decision is final', OLD.id, OLD.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$
"""


def _is_lock_timeout(error: Exception) -> bool:
    orig = getattr(error, "orig", error)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code == "55P03" or "LockNotAvailable" in type(orig).__name__ or "lock timeout" in str(error)


def _ddl(connection, statement: str) -> None:
    for attempt in range(_LOCK_RETRIES):
        try:
            connection.execute(sa.text(statement))
            return
        except sa.exc.DBAPIError as error:
            if not _is_lock_timeout(error) or attempt == _LOCK_RETRIES - 1:
                raise
            time.sleep(min(0.2 * 2**attempt, 5.0))


def _constraint_exists(connection) -> bool:
    return bool(
        connection.execute(
            sa.text(f"SELECT 1 FROM pg_constraint WHERE conrelid = '{_TABLE}'::regclass AND conname = :n"),
            {"n": _CHECK},
        ).first()
    )


def upgrade() -> None:
    if op.get_context().as_sql:  # SQL-script mode: plain statements in the script's transaction
        op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} CHECK ({_CHECK_SQL})")
        op.execute(_FUNCTION_SQL)
        op.execute(
            f"CREATE TRIGGER {_TRIGGER} BEFORE UPDATE ON {_TABLE} FOR EACH ROW EXECUTE FUNCTION {_FUNCTION}()"
        )
        return
    connection = op.get_bind()
    inconsistent = connection.execute(
        sa.text(f"SELECT count(*) FROM {_TABLE} WHERE NOT ({_CHECK_SQL})")
    ).scalar_one()
    if inconsistent:
        raise RuntimeError(
            f"Cannot add {_CHECK}: {inconsistent} approval request(s) have a status that does not "
            "match decided_by/decided_at. Fix those rows and run the migration again."
        )
    with op.get_context().autocommit_block():
        connection.execute(sa.text(f"SET lock_timeout = '{_LOCK_TIMEOUT}'"))
        try:
            if not _constraint_exists(connection):
                _ddl(connection, f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} CHECK ({_CHECK_SQL}) NOT VALID")
            connection.execute(sa.text(f"ALTER TABLE {_TABLE} VALIDATE CONSTRAINT {_CHECK}"))
            connection.execute(sa.text(_FUNCTION_SQL))
            _ddl(connection, f"DROP TRIGGER IF EXISTS {_TRIGGER} ON {_TABLE}")
            _ddl(
                connection,
                f"CREATE TRIGGER {_TRIGGER} BEFORE UPDATE ON {_TABLE} FOR EACH ROW EXECUTE FUNCTION {_FUNCTION}()",
            )
        finally:
            connection.execute(sa.text("RESET lock_timeout"))


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {_TRIGGER} ON {_TABLE}")
    op.execute(f"DROP FUNCTION IF EXISTS {_FUNCTION}()")
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CHECK}")
