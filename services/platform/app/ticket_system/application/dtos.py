"""Application-layer DTOs for the Ticket System context."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TicketDTO:
    id: UUID
    org_id: UUID
    category_id: UUID | None
    discord_guild_id: str
    ticket_number: int
    discord_channel_id: str
    title: str
    status: str
    opener_discord_user_id: str | None
    opener_user_id: UUID | None
    claimed_by_discord_user_id: str | None
    claimed_by_user_id: UUID | None
    closed_at: datetime | None
    closed_by_discord_user_id: str | None
    closed_by_user_id: UUID | None
    created_at: datetime
    resolved_at: datetime | None = None
    resolved_by_discord_user_id: str | None = None
    resolved_by_user_id: UUID | None = None
    priority: str = "normal"
    escalated_at: datetime | None = None
    escalated_by_user_id: UUID | None = None
    escalated_to_user_id: UUID | None = None
    escalation_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TicketPanelDTO:
    """A ticket panel the bot posted in Discord."""

    discord_guild_id: str
    discord_channel_id: str
    discord_message_id: str
    posted_at: datetime


@dataclass(frozen=True, slots=True)
class TicketCategoryDTO:
    id: UUID
    org_id: UUID
    discord_guild_id: str
    name: str
    discord_category_channel_id: str
    staff_discord_role_ids: list[str]
    is_active: bool
    version: int = 1


@dataclass(frozen=True, slots=True)
class TicketMessageDTO:
    id: UUID
    org_id: UUID
    ticket_id: UUID
    body: str
    author_discord_user_id: str | None
    author_user_id: UUID | None
    discord_message_id: str | None
    is_internal: bool
    created_at: datetime
    delivery_status: str | None = None


@dataclass(frozen=True, slots=True)
class TicketTimelineEntryDTO:
    """One thing that happened to a ticket (or one of its orders), for its activity history."""

    occurred_at: datetime
    action: str
    actor_user_id: UUID | None
    details: dict


@dataclass(frozen=True, slots=True)
class ReplyDeliveryDTO:
    """A website reply the bot is to post in its ticket's Discord channel."""

    message_id: UUID
    ticket_id: UUID
    discord_channel_id: str
    body: str
    author_name: str


@dataclass(frozen=True, slots=True)
class TicketAttachmentDTO:
    id: UUID
    org_id: UUID
    ticket_id: UUID
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by_user_id: UUID | None
    uploaded_by_discord_user_id: str | None
    discord_attachment_id: str | None
    created_at: datetime
