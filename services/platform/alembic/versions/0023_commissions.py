"""staff commissions (recorded only)

* ticket_system.orders: paid_at (when the payment became "received"), and a snapshot of the
  commission recorded at that moment: commission_user_id, commission_amount (numeric(12,2)),
  commission_currency. All nullable: existing orders have none.
* ticket_system.commission_rules - one rule per (organization, staff member): a percent of
  the order price (0-100) or a fixed amount per order in a three-letter currency.
* ticket_system.commission_approvals - a manager's approval of one member's statement for
  one month ('YYYY-MM'), storing the totals approved.

Nullable columns on orders and new tables: catalog-only changes inside the revision's
transaction.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_TS = sa.TIMESTAMP(timezone=True)
_S = "ticket_system"


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("orders", sa.Column("paid_at", _TS, nullable=True), schema=_S)
    op.add_column("orders", sa.Column("commission_user_id", _UUID, nullable=True), schema=_S)
    op.add_column("orders", sa.Column("commission_amount", sa.Numeric(12, 2), nullable=True), schema=_S)
    op.add_column("orders", sa.Column("commission_currency", sa.String(3), nullable=True), schema=_S)
    op.create_index("ix_orders_org_id_paid_at", "orders", ["org_id", "paid_at"], schema=_S)
    op.create_table(
        "commission_rules",
        sa.Column("org_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("updated_by_user_id", _UUID, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.CheckConstraint("kind IN ('percent','fixed')", name="ck_commission_rules_kind"),
        sa.CheckConstraint("value >= 0", name="ck_commission_rules_value"),
        sa.CheckConstraint("kind <> 'percent' OR value <= 100", name="ck_commission_rules_percent"),
        sa.CheckConstraint("kind <> 'fixed' OR currency ~ '^[A-Z]{3}$'", name="ck_commission_rules_currency"),
        schema=_S,
    )
    op.create_table(
        "commission_approvals",
        sa.Column("org_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, primary_key=True),
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("totals", postgresql.JSONB(), nullable=False),
        sa.Column("approved_by_user_id", _UUID, nullable=False),
        sa.Column("approved_at", _TS, nullable=False),
        sa.CheckConstraint("month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'", name="ck_commission_approvals_month"),
        schema=_S,
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table("commission_approvals", schema=_S)
    op.drop_table("commission_rules", schema=_S)
    op.drop_index("ix_orders_org_id_paid_at", table_name="orders", schema=_S)
    for column in ("commission_currency", "commission_amount", "commission_user_id", "paid_at"):
        op.drop_column("orders", column, schema=_S)
