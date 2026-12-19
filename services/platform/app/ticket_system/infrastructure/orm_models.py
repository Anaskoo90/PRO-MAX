"""SQLAlchemy ORM models for the `ticket_system` schema — infrastructure-
layer only, per ADR-005..009 (domain layer never imports this module).

org_id / discord_guild_id / opener_*/closed_*_user_id are cross-schema
references to identity.organizations / identity.users — not hard FKs, per
the platform's standing rule for cross-context refs (see boards/
infrastructure/orm_models.py's identical note)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Widened in Phase 1B (migration 0009) to add 'claimed' — same incremental
# discipline as every other addition in this context (see entities.py's
# module docstring).
_TICKET_STATUS_CHECK = "status IN ('open','claimed','resolved','closed')"
_ACTIVE_TICKET_STATUSES = "status IN ('open','claimed','resolved')"


class TicketSystemBase(DeclarativeBase):
    # Same reasoning as every other context's Base: bare Mapped[datetime]
    # binds timezone-naive by default, but the actual Postgres columns are
    # TIMESTAMPTZ and utcnow() is tz-aware.
    type_annotation_map = {datetime: DateTime(timezone=True)}


class TicketOrmModel(TicketSystemBase):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(_TICKET_STATUS_CHECK, name="ck_tickets_status"),
        CheckConstraint("priority IN ('low','normal','high','urgent')", name="ck_tickets_priority"),
        UniqueConstraint("org_id", "ticket_number", name="uq_tickets_org_id_ticket_number"),
        Index("ix_tickets_org_id", "org_id"),
        Index("ix_tickets_org_id_status", "org_id", "status"),
        Index("ix_tickets_category_id", "category_id"),
        # At most one active (open or claimed) ticket per Discord channel —
        # a closed ticket's channel could in principle be reused/archived
        # later.
        Index(
            "uq_tickets_discord_channel_id_active",
            "discord_channel_id",
            unique=True,
            postgresql_where=text(_ACTIVE_TICKET_STATUSES),
        ),
        # Plain (non-partial) index so get_by_discord_channel_id — the
        # hottest bot-facing lookup, hit on every control-view button press
        # — doesn't fall back to a sequential scan once a ticket is closed
        # (the partial index above only covers open/claimed rows).
        Index("ix_tickets_discord_channel_id", "discord_channel_id"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("ticket_system.ticket_categories.id", ondelete="SET NULL"),
        nullable=True,
    )
    discord_guild_id: Mapped[str] = mapped_column(String, nullable=False)
    ticket_number: Mapped[int] = mapped_column(Integer, nullable=False)
    discord_channel_id: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="open")
    opener_discord_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    opener_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    claimed_by_discord_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    claimed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    closed_by_discord_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    closed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(nullable=True)
    resolved_by_discord_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal", server_default=text("'normal'"))
    escalated_at: Mapped[datetime | None] = mapped_column(nullable=True)
    escalated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    escalated_to_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    escalation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))


class TicketNumberSequenceOrmModel(TicketSystemBase):
    """One row per org — next_ticket_number() upserts and increments this
    atomically so concurrent ticket creation never allocates duplicate
    numbers within an org."""

    __tablename__ = "ticket_number_sequences"
    __table_args__ = ({"schema": "ticket_system"},)

    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    next_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class TicketCategoryOrmModel(TicketSystemBase):
    __tablename__ = "ticket_categories"
    __table_args__ = (
        Index("ix_ticket_categories_discord_guild_id", "discord_guild_id"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    discord_guild_id: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    discord_category_channel_id: Mapped[str] = mapped_column(String, nullable=False)
    staff_discord_role_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class TicketMessageOrmModel(TicketSystemBase):
    __tablename__ = "ticket_messages"
    __table_args__ = (
        UniqueConstraint(
            "discord_message_id",
            name="uq_ticket_messages_discord_message_id",
        ),
        Index(
            "ix_ticket_messages_org_ticket_created_at",
            "org_id",
            "ticket_id",
            "created_at",
        ),
        CheckConstraint(
            "delivery_status IS NULL OR delivery_status IN ('pending', 'sent', 'failed')",
            name="ck_ticket_messages_delivery_status",
        ),
        Index(
            "ix_ticket_messages_pending_delivery",
            "created_at",
            postgresql_where=text("delivery_status = 'pending'"),
        ),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("ticket_system.tickets.id", ondelete="CASCADE"),
        nullable=False,
    )
    body: Mapped[str] = mapped_column(String(length=10_000), nullable=False)
    author_discord_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    discord_message_id: Mapped[str | None] = mapped_column(String, nullable=True)
    is_internal: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now()")
    )
    # Website replies on their way to Discord (see TicketMessage.delivery_status).
    delivery_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    delivery_attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default=text("0"))
    delivery_lease_until: Mapped[datetime | None] = mapped_column(nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(nullable=True)


class TicketAttachmentOrmModel(TicketSystemBase):
    __tablename__ = "ticket_attachments"
    __table_args__ = (
        UniqueConstraint(
            "storage_key", name="uq_ticket_attachments_storage_key"
        ),
        UniqueConstraint(
            "discord_attachment_id",
            name="uq_ticket_attachments_discord_attachment_id",
        ),
        Index(
            "ix_ticket_attachments_org_ticket_created_at",
            "org_id",
            "ticket_id",
            "created_at",
        ),
        CheckConstraint("size_bytes > 0", name="ck_ticket_attachments_size"),
        CheckConstraint(
            "char_length(sha256) = 64", name="ck_ticket_attachments_sha256"
        ),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("ticket_system.tickets.id", ondelete="CASCADE"),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(String(length=500), nullable=False)
    filename: Mapped[str] = mapped_column(String(length=255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(length=100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(length=64), nullable=False)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    uploaded_by_discord_user_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    discord_attachment_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now()")
    )


class TicketAuditLogOrmModel(TicketSystemBase):
    """Append-only — no deleted_at, no update/delete in the repository."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_ticket_system_audit_logs_org_id_occurred_at", "org_id", "occurred_at"),
        Index("ix_ticket_system_audit_logs_category", "category"),
        Index("ix_ticket_system_audit_logs_resource", "org_id", "resource_type", "resource_id"),
        CheckConstraint("category IN ('ticket_change')", name="ck_ticket_system_audit_logs_category"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    resource_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_id: Mapped[str] = mapped_column(String, nullable=False)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))


class OrderNumberSequenceOrmModel(TicketSystemBase):
    """One row per org, incremented atomically (same pattern as ticket numbers)."""

    __tablename__ = "order_number_sequences"
    __table_args__ = ({"schema": "ticket_system"},)

    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    next_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class OrderOrmModel(TicketSystemBase):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("org_id", "order_number", name="uq_orders_org_id_order_number"),
        CheckConstraint(
            "payment_status IN ('pending','partially_paid','received','refunded')", name="ck_orders_payment_status"
        ),
        CheckConstraint(
            "fulfillment_status IN ('new','in_progress','delivered','cancelled')", name="ck_orders_fulfillment_status"
        ),
        CheckConstraint("amount >= 0", name="ck_orders_amount_non_negative"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_orders_currency"),
        Index("ix_orders_org_id_created_at", "org_id", "created_at"),
        Index("ix_orders_ticket_id", "ticket_id"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    order_number: Mapped[int] = mapped_column(Integer, nullable=False)
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("ticket_system.tickets.id", ondelete="SET NULL"), nullable=True
    )
    customer_discord_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    amount = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    payment_status: Mapped[str] = mapped_column(String, nullable=False)
    fulfillment_status: Mapped[str] = mapped_column(String, nullable=False)
    assignee_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    commission_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    commission_amount = mapped_column(Numeric(12, 2), nullable=True)
    commission_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    amount_paid = mapped_column(Numeric(12, 2), nullable=False, default=0, server_default=text("0"))
    commission_rule_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    commission_rule_value = mapped_column(Numeric(12, 2), nullable=True)


class OrderPaymentOrmModel(TicketSystemBase):
    """The payments ledger: one row per payment or refund, never edited (voided instead)."""

    __tablename__ = "order_payments"
    __table_args__ = (
        CheckConstraint("kind IN ('payment','refund')", name="ck_order_payments_kind"),
        CheckConstraint(
            "method IN ('cash','bank_transfer','card','wallet','paypal','crypto','other')",
            name="ck_order_payments_method",
        ),
        CheckConstraint("amount >= 0", name="ck_order_payments_amount"),
        Index("ix_order_payments_order", "order_id", "recorded_at"),
        Index("ix_order_payments_org_recorded", "org_id", "recorded_at"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    order_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("ticket_system.orders.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    amount = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    commission_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    commission_amount = mapped_column(Numeric(12, 2), nullable=True)
    commission_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    voided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)


class CommissionRuleOrmModel(TicketSystemBase):
    __tablename__ = "commission_rules"
    __table_args__ = (
        CheckConstraint("kind IN ('percent','fixed')", name="ck_commission_rules_kind"),
        CheckConstraint("value >= 0", name="ck_commission_rules_value"),
        CheckConstraint("kind <> 'percent' OR value <= 100", name="ck_commission_rules_percent"),
        CheckConstraint("kind <> 'fixed' OR currency ~ '^[A-Z]{3}$'", name="ck_commission_rules_currency"),
        {"schema": "ticket_system"},
    )

    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    value = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CommissionApprovalOrmModel(TicketSystemBase):
    """A manager's approval of one person's statement for one month, with the totals approved."""

    __tablename__ = "commission_approvals"
    __table_args__ = (
        CheckConstraint("month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'", name="ck_commission_approvals_month"),
        {"schema": "ticket_system"},
    )

    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    totals = mapped_column(JSONB, nullable=False)
    approved_by_user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TicketPanelOrmModel(TicketSystemBase):
    """A ticket panel the bot posted (/ticket-panel-post): where customers open tickets."""

    __tablename__ = "ticket_panels"
    __table_args__ = (Index("ix_ticket_panels_org", "org_id", "posted_at"), {"schema": "ticket_system"})

    discord_message_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    discord_guild_id: Mapped[str] = mapped_column(String(32), nullable=False)
    discord_channel_id: Mapped[str] = mapped_column(String(32), nullable=False)
    posted_by_discord_user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BotHeartbeatOrmModel(TicketSystemBase):
    """When the Discord bot last asked the API for work for a server (it does every few seconds)."""

    __tablename__ = "bot_heartbeats"
    __table_args__ = (Index("ix_bot_heartbeats_org", "org_id"), {"schema": "ticket_system"})

    discord_guild_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ServerErrorOrmModel(TicketSystemBase):
    """An unexpected 500: its type and route only, never the message or the request."""

    __tablename__ = "server_errors"
    __table_args__ = (
        Index("ix_server_errors_org_time", "org_id", "occurred_at"),
        Index("ix_server_errors_time", "occurred_at"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    route: Mapped[str] = mapped_column(String(300), nullable=False)
    error_type: Mapped[str] = mapped_column(String(200), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(100), nullable=True)


class OpsAlertOrmModel(TicketSystemBase):
    """A problem the owners were told about (bot down, replies stuck), open until it clears."""

    __tablename__ = "ops_alerts"
    __table_args__ = (
        CheckConstraint("kind IN ('bot_down','replies_stuck','server_errors')", name="ck_ops_alerts_kind"),
        Index("uq_ops_alerts_open", "org_id", "kind", unique=True, postgresql_where=text("closed_at IS NULL")),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StaffingSettingsOrmModel(TicketSystemBase):
    """Per organization: whether tickets are handed over at shift end and shared out automatically."""

    __tablename__ = "staffing_settings"
    __table_args__ = ({"schema": "ticket_system"},)

    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    auto_assign: Mapped[bool] = mapped_column(nullable=False, default=False, server_default=text("false"))
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ShiftOrmModel(TicketSystemBase):
    __tablename__ = "shifts"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_shifts_weekday"),
        CheckConstraint("end_time > start_time", name="ck_shifts_order"),
        Index("ix_shifts_org_id", "org_id"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    weekday: Mapped[int] = mapped_column(Integer, nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default="UTC")


class LeaveRequestOrmModel(TicketSystemBase):
    __tablename__ = "leave_requests"
    __table_args__ = (
        CheckConstraint("status IN ('pending','approved','rejected','cancelled')", name="ck_leave_requests_status"),
        CheckConstraint("end_date >= start_date", name="ck_leave_requests_dates"),
        Index("ix_leave_requests_org_id_start_date", "org_id", "start_date"),
        {"schema": "ticket_system"},
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    start_date = mapped_column(Date, nullable=False)
    end_date = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DiscordMemberNameOrmModel(TicketSystemBase):
    """The display name the bot last saw for a Discord user, per organization."""

    __tablename__ = "discord_member_names"
    __table_args__ = ({"schema": "ticket_system"},)

    org_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    discord_user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
