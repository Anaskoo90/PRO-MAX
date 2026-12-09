"""Schema invariants the application's security relies on, checked against the live database.

Review finding M1. A failed migration run could leave the database claiming a version
(alembic_version) while objects that version created were missing: the downgrade of 0016
committed the removal of its indexes and CHECK early (autocommit block for DROP INDEX
CONCURRENTLY) and a later failure rolled the version stamp back, after which
`alembic upgrade head` skipped 0016 and reported success.

``missing_invariants`` lists every required object that is absent, invalid or not
validated for the database's current version. It is run by alembic after every
migration run (env.py), so such a state can no longer be reported as success, and it can
be run from the app or an operator script.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection


@dataclass(frozen=True, slots=True)
class Invariant:
    since: int  # first revision (numeric) that creates it
    kind: str  # "index" | "unique_index" | "check" | "check_enforced" | "trigger"
    schema: str
    table: str
    name: str


INVARIANTS: tuple[Invariant, ...] = (
    Invariant(16, "unique_index", "identity", "sessions", "ux_sessions_refresh_token_hash"),
    Invariant(16, "unique_index", "identity", "sessions", "ux_sessions_one_active_per_family"),
    Invariant(16, "index", "identity", "sessions", "ix_sessions_family_id"),
    Invariant(16, "check", "identity", "sessions", "ck_sessions_rotated_implies_revoked"),
    Invariant(
        17,
        "check",
        "workflow_engine",
        "workflow_approval_requests",
        "ck_workflow_approval_requests_decision_consistent",
    ),
    Invariant(
        17,
        "trigger",
        "workflow_engine",
        "workflow_approval_requests",
        "trg_workflow_approval_decision_is_final",
    ),
    Invariant(18, "index", "identity", "sessions", "ix_sessions_family_roots_created_at"),
    # Enforced for every write; may stay NOT VALID when historical self-approvals exist (0019).
    Invariant(
        19,
        "check_enforced",
        "workflow_engine",
        "workflow_approval_requests",
        "ck_workflow_approval_requests_no_self_approval",
    ),
    # Username uniqueness per organization depends on this index alone (0020).
    Invariant(20, "unique_index", "identity", "users", "ux_users_org_username"),
)

_INDEX_SQL = text(
    "SELECT i.indisvalid AND i.indisready AS ok, i.indisunique AS is_unique "
    "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = :schema AND c.relname = :name "
    "AND i.indrelid = to_regclass(:qualified_table)"
)
_CHECK_SQL = text(
    "SELECT convalidated FROM pg_constraint "
    "WHERE conrelid = to_regclass(:qualified_table) AND conname = :name AND contype = 'c'"
)
_TRIGGER_SQL = text(
    "SELECT tgenabled <> 'D' FROM pg_trigger "
    "WHERE tgrelid = to_regclass(:qualified_table) AND tgname = :name AND NOT tgisinternal"
)


def _numeric(version: str | None) -> int:
    try:
        return int(version or 0)
    except ValueError:
        return 0


def current_version(connection: Connection) -> str | None:
    exists = connection.execute(text("SELECT to_regclass('identity.alembic_version')")).scalar()
    if exists is None:
        return None
    return connection.execute(text("SELECT version_num FROM identity.alembic_version")).scalar()


def missing_invariants(connection: Connection, version: str | None = None) -> list[str]:
    """Describe every invariant required at ``version`` (default: the database's own) that
    is absent, invalid or not validated. Empty list = consistent."""
    level = _numeric(version if version is not None else current_version(connection))
    problems: list[str] = []
    for inv in INVARIANTS:
        if level < inv.since:
            continue
        params = {
            "schema": inv.schema,
            "name": inv.name,
            "qualified_table": f"{inv.schema}.{inv.table}",
        }
        if inv.kind in ("index", "unique_index"):
            row = connection.execute(_INDEX_SQL, params).first()
            if row is None:
                problems.append(f"{inv.schema}.{inv.name}: index missing")
            elif not row.ok:
                problems.append(f"{inv.schema}.{inv.name}: index invalid")
            elif inv.kind == "unique_index" and not row.is_unique:
                problems.append(f"{inv.schema}.{inv.name}: index is not unique")
        elif inv.kind in ("check", "check_enforced"):
            validated = connection.execute(_CHECK_SQL, params).scalar()
            if validated is None:
                problems.append(f"{inv.schema}.{inv.table}.{inv.name}: CHECK missing")
            elif not validated and inv.kind == "check":
                problems.append(f"{inv.schema}.{inv.table}.{inv.name}: CHECK not validated")
        elif inv.kind == "trigger":
            enabled = connection.execute(_TRIGGER_SQL, params).scalar()
            if not enabled:
                problems.append(f"{inv.schema}.{inv.table}.{inv.name}: trigger missing or disabled")
    return problems


def assert_invariants(connection: Connection, version: str | None = None) -> None:
    problems = missing_invariants(connection, version)
    if problems:
        level = version if version is not None else current_version(connection)
        raise RuntimeError(
            f"Database schema at revision {level} is missing required security invariants: "
            + "; ".join(problems)
            + ". The database must not be used in this state. Repair: run "
            "`alembic downgrade 0015` followed by `alembic upgrade head` (both idempotent), "
            "after removing whatever blocked the original migration."
        )
