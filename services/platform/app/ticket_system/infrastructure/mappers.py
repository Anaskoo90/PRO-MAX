"""ORM row <-> domain entity mapping for the Ticket System context."""

from __future__ import annotations

from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.ticket_system.domain.audit import TicketAuditEventCategory, TicketAuditLogRecord
from app.ticket_system.domain.entities import (
    Ticket,
    TicketAttachment,
    TicketCategory,
    TicketMessage,
    TicketPriority,
    TicketStatus,
)
from app.ticket_system.infrastructure.orm_models import (
    TicketAttachmentOrmModel,
    TicketAuditLogOrmModel,
    TicketCategoryOrmModel,
    TicketMessageOrmModel,
    TicketOrmModel,
)


def ticket_to_domain(row: TicketOrmModel) -> Ticket:
    return Ticket(
        id=EntityId(row.id),
        org_id=OrgId(row.org_id),
        category_id=EntityId(row.category_id) if row.category_id else None,
        discord_guild_id=row.discord_guild_id,
        ticket_number=row.ticket_number,
        discord_channel_id=row.discord_channel_id,
        title=row.title,
        status=TicketStatus(row.status),
        opener_discord_user_id=row.opener_discord_user_id,
        opener_user_id=UserId(row.opener_user_id) if row.opener_user_id else None,
        claimed_by_discord_user_id=row.claimed_by_discord_user_id,
        claimed_by_user_id=UserId(row.claimed_by_user_id) if row.claimed_by_user_id else None,
        closed_at=row.closed_at,
        closed_by_discord_user_id=row.closed_by_discord_user_id,
        closed_by_user_id=UserId(row.closed_by_user_id) if row.closed_by_user_id else None,
        resolved_at=row.resolved_at,
        resolved_by_discord_user_id=row.resolved_by_discord_user_id,
        resolved_by_user_id=UserId(row.resolved_by_user_id) if row.resolved_by_user_id else None,
        priority=TicketPriority(row.priority),
        escalated_at=row.escalated_at,
        escalated_by_user_id=UserId(row.escalated_by_user_id) if row.escalated_by_user_id else None,
        escalated_to_user_id=UserId(row.escalated_to_user_id) if row.escalated_to_user_id else None,
        escalation_reason=row.escalation_reason,
        created_at=row.created_at,
        version=row.version,
    )


def ticket_to_orm(entity: Ticket, row: TicketOrmModel | None = None) -> TicketOrmModel:
    row = row or TicketOrmModel(id=entity.id)
    row.org_id = entity.org_id
    row.category_id = entity.category_id
    row.discord_guild_id = entity.discord_guild_id
    row.ticket_number = entity.ticket_number
    row.discord_channel_id = entity.discord_channel_id
    row.title = entity.title
    row.status = entity.status.value
    row.opener_discord_user_id = entity.opener_discord_user_id
    row.opener_user_id = entity.opener_user_id
    row.claimed_by_discord_user_id = entity.claimed_by_discord_user_id
    row.claimed_by_user_id = entity.claimed_by_user_id
    row.closed_at = entity.closed_at
    row.closed_by_discord_user_id = entity.closed_by_discord_user_id
    row.closed_by_user_id = entity.closed_by_user_id
    row.resolved_at = entity.resolved_at
    row.resolved_by_discord_user_id = entity.resolved_by_discord_user_id
    row.resolved_by_user_id = entity.resolved_by_user_id
    row.priority = entity.priority.value
    row.escalated_at = entity.escalated_at
    row.escalated_by_user_id = entity.escalated_by_user_id
    row.escalated_to_user_id = entity.escalated_to_user_id
    row.escalation_reason = entity.escalation_reason
    row.created_at = entity.created_at
    return row


def ticket_category_to_domain(row: TicketCategoryOrmModel) -> TicketCategory:
    return TicketCategory(
        id=EntityId(row.id),
        org_id=OrgId(row.org_id),
        discord_guild_id=row.discord_guild_id,
        name=row.name,
        discord_category_channel_id=row.discord_category_channel_id,
        staff_discord_role_ids=list(row.staff_discord_role_ids),
        is_active=row.is_active,
        version=row.version,
    )


def ticket_category_to_orm(
    entity: TicketCategory, row: TicketCategoryOrmModel | None = None
) -> TicketCategoryOrmModel:
    row = row or TicketCategoryOrmModel(id=entity.id)
    row.org_id = entity.org_id
    row.discord_guild_id = entity.discord_guild_id
    row.name = entity.name
    row.discord_category_channel_id = entity.discord_category_channel_id
    row.staff_discord_role_ids = list(entity.staff_discord_role_ids)
    row.is_active = entity.is_active
    return row


def ticket_message_to_domain(row: TicketMessageOrmModel) -> TicketMessage:
    return TicketMessage(
        id=EntityId(row.id),
        org_id=OrgId(row.org_id),
        ticket_id=EntityId(row.ticket_id),
        body=row.body,
        author_discord_user_id=row.author_discord_user_id,
        author_user_id=UserId(row.author_user_id) if row.author_user_id else None,
        discord_message_id=row.discord_message_id,
        is_internal=row.is_internal,
        created_at=row.created_at,
        delivery_status=row.delivery_status,
        delivered_at=row.delivered_at,
    )


def ticket_message_to_orm(entity: TicketMessage) -> TicketMessageOrmModel:
    return TicketMessageOrmModel(
        id=entity.id,
        org_id=entity.org_id,
        ticket_id=entity.ticket_id,
        body=entity.body,
        author_discord_user_id=entity.author_discord_user_id,
        author_user_id=entity.author_user_id,
        discord_message_id=entity.discord_message_id,
        is_internal=entity.is_internal,
        created_at=entity.created_at,
        delivery_status=entity.delivery_status,
        delivered_at=entity.delivered_at,
    )


def ticket_attachment_to_domain(row: TicketAttachmentOrmModel) -> TicketAttachment:
    return TicketAttachment(
        id=EntityId(row.id),
        org_id=OrgId(row.org_id),
        ticket_id=EntityId(row.ticket_id),
        storage_key=row.storage_key,
        filename=row.filename,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        uploaded_by_user_id=(
            UserId(row.uploaded_by_user_id) if row.uploaded_by_user_id else None
        ),
        uploaded_by_discord_user_id=row.uploaded_by_discord_user_id,
        discord_attachment_id=row.discord_attachment_id,
        created_at=row.created_at,
    )


def ticket_attachment_to_orm(
    entity: TicketAttachment,
) -> TicketAttachmentOrmModel:
    return TicketAttachmentOrmModel(
        id=entity.id,
        org_id=entity.org_id,
        ticket_id=entity.ticket_id,
        storage_key=entity.storage_key,
        filename=entity.filename,
        content_type=entity.content_type,
        size_bytes=entity.size_bytes,
        sha256=entity.sha256,
        uploaded_by_user_id=entity.uploaded_by_user_id,
        uploaded_by_discord_user_id=entity.uploaded_by_discord_user_id,
        discord_attachment_id=entity.discord_attachment_id,
        created_at=entity.created_at,
    )


def audit_log_to_domain(row: TicketAuditLogOrmModel) -> TicketAuditLogRecord:
    return TicketAuditLogRecord(
        id=EntityId(row.id),
        org_id=OrgId(row.org_id),
        category=TicketAuditEventCategory(row.category),
        action=row.action,
        actor_user_id=UserId(row.actor_user_id) if row.actor_user_id else None,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        metadata=row.metadata_,
        occurred_at=row.occurred_at,
    )


def audit_log_to_orm(entity: TicketAuditLogRecord) -> TicketAuditLogOrmModel:
    return TicketAuditLogOrmModel(
        id=entity.id,
        org_id=entity.org_id,
        category=entity.category.value,
        action=entity.action,
        actor_user_id=entity.actor_user_id,
        resource_type=entity.resource_type,
        resource_id=entity.resource_id,
        metadata_=entity.metadata,
        occurred_at=entity.occurred_at,
    )
