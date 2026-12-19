"""Orders get a payments ledger; commission is earned from what is actually paid.

ticket_system.order_payments holds each payment and refund (amount, method, reference, who
recorded it, the commission it added or took back; voided instead of deleted). Orders gain
amount_paid, the earner's rule snapshot (commission_rule_kind / commission_rule_value), and
the payment status "partially_paid".

Existing orders are carried over: a received order gets one payment of its price (dated when
it was paid, method "other") carrying its stored commission; a refunded one also gets a
refund taking that commission back (dated at its last update). The stored commission becomes
the rule snapshot as a fixed amount, which gives the same figures.

Revision ID: 0033
Revises: 0032
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

_S = "ticket_system"


def upgrade() -> None:
    op.create_table(
        "order_payments",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", UUID(as_uuid=True), nullable=False),
        sa.Column(
            "order_id", UUID(as_uuid=True), sa.ForeignKey(f"{_S}.orders.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("reference", sa.String(120), nullable=True),
        sa.Column("recorded_by_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("commission_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("commission_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("commission_currency", sa.String(3), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint("kind IN ('payment','refund')", name="ck_order_payments_kind"),
        sa.CheckConstraint(
            "method IN ('cash','bank_transfer','card','wallet','paypal','crypto','other')",
            name="ck_order_payments_method",
        ),
        sa.CheckConstraint("amount >= 0", name="ck_order_payments_amount"),
        schema=_S,
    )
    op.create_index("ix_order_payments_order", "order_payments", ["order_id", "recorded_at"], schema=_S)
    op.create_index("ix_order_payments_org_recorded", "order_payments", ["org_id", "recorded_at"], schema=_S)
    op.add_column(
        "orders", sa.Column("amount_paid", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")), schema=_S
    )
    op.add_column("orders", sa.Column("commission_rule_kind", sa.String(16), nullable=True), schema=_S)
    op.add_column("orders", sa.Column("commission_rule_value", sa.Numeric(12, 2), nullable=True), schema=_S)
    op.drop_constraint("ck_orders_payment_status", "orders", schema=_S)
    op.create_check_constraint(
        "ck_orders_payment_status", "orders", "payment_status IN ('pending','partially_paid','received','refunded')",
        schema=_S,
    )

    op.execute(f"""
        INSERT INTO {_S}.order_payments (id, org_id, order_id, kind, amount, currency, method, recorded_by_user_id,
                                         recorded_at, commission_user_id, commission_amount, commission_currency)
        SELECT gen_random_uuid(), org_id, id, 'payment', amount, currency, 'other', created_by_user_id,
               COALESCE(paid_at, updated_at), commission_user_id, commission_amount, commission_currency
        FROM {_S}.orders WHERE payment_status IN ('received', 'refunded')
    """)
    op.execute(f"""
        INSERT INTO {_S}.order_payments (id, org_id, order_id, kind, amount, currency, method, recorded_by_user_id,
                                         recorded_at, commission_user_id, commission_amount, commission_currency)
        SELECT gen_random_uuid(), org_id, id, 'refund', amount, currency, 'other', created_by_user_id,
               GREATEST(updated_at, COALESCE(paid_at, updated_at) + interval '1 second'),
               commission_user_id, -commission_amount, commission_currency
        FROM {_S}.orders WHERE payment_status = 'refunded'
    """)
    op.execute(f"""
        UPDATE {_S}.orders SET
            amount_paid = CASE WHEN payment_status = 'received' THEN amount ELSE 0 END,
            commission_rule_kind = CASE WHEN commission_user_id IS NOT NULL THEN 'fixed' END,
            commission_rule_value = CASE WHEN commission_user_id IS NOT NULL THEN commission_amount END,
            commission_amount = CASE WHEN payment_status = 'refunded' AND commission_user_id IS NOT NULL
                                     THEN 0 ELSE commission_amount END
    """)


def downgrade() -> None:
    # Back to one stored commission per order (what its payments earned) and three statuses.
    op.execute(f"""
        UPDATE {_S}.orders o SET commission_amount = (
            SELECT COALESCE(sum(p.commission_amount), 0) FROM {_S}.order_payments p
            WHERE p.order_id = o.id AND p.kind = 'payment' AND p.voided_at IS NULL
        ) WHERE commission_user_id IS NOT NULL
    """)
    op.execute(f"UPDATE {_S}.orders SET payment_status = 'pending', paid_at = NULL WHERE payment_status = 'partially_paid'")
    op.drop_constraint("ck_orders_payment_status", "orders", schema=_S)
    op.create_check_constraint(
        "ck_orders_payment_status", "orders", "payment_status IN ('pending','received','refunded')", schema=_S
    )
    for column in ("commission_rule_value", "commission_rule_kind", "amount_paid"):
        op.drop_column("orders", column, schema=_S)
    op.drop_index("ix_order_payments_org_recorded", table_name="order_payments", schema=_S)
    op.drop_index("ix_order_payments_order", table_name="order_payments", schema=_S)
    op.drop_table("order_payments", schema=_S)
