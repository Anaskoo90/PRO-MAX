"""discord member links

* discord_integration.member_link_codes: one-time codes a member takes from the website and types
  with /link-account in Discord (hashed, 10-minute expiry, single use).
* discord_integration.member_links: which Discord account is which GuildDesk member, per
  organization (primary key org_id + user_id; unique org_id + discord_user_id).
* The module's audit category check also allows 'member_link_change'.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "discord_integration"
_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "member_link_codes",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.UniqueConstraint("code_hash", name="uq_member_link_codes_code_hash"),
        schema=_S,
    )
    op.create_index("ix_member_link_codes_org_user", "member_link_codes", ["org_id", "user_id"], schema=_S)
    op.create_table(
        "member_links",
        sa.Column("org_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, primary_key=True),
        sa.Column("discord_user_id", sa.String(32), nullable=False),
        sa.Column("linked_in_discord_guild_id", sa.String(32), nullable=False),
        sa.Column("linked_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "discord_user_id", name="uq_member_links_org_discord_user"),
        schema=_S,
    )
    op.drop_constraint("ck_discord_integration_audit_logs_category", "audit_logs", schema=_S, type_="check")
    op.create_check_constraint("ck_discord_integration_audit_logs_category", "audit_logs",
                               "category IN ('guild_link_change','member_link_change')", schema=_S)


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DELETE FROM discord_integration.audit_logs WHERE category = 'member_link_change'")
    op.drop_constraint("ck_discord_integration_audit_logs_category", "audit_logs", schema=_S, type_="check")
    op.create_check_constraint("ck_discord_integration_audit_logs_category", "audit_logs",
                               "category IN ('guild_link_change')", schema=_S)
    op.drop_table("member_links", schema=_S)
    op.drop_index("ix_member_link_codes_org_user", table_name="member_link_codes", schema=_S)
    op.drop_table("member_link_codes", schema=_S)
