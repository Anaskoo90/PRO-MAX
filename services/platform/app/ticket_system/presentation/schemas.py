"""Request/response schemas for the Ticket System API. Kept separate from
application-layer DTOs so the wire contract can evolve independently of
the internal DTO shape."""

from __future__ import annotations

from typing import Literal

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

TicketMessageBody = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000),
]


class CreateTicketRequest(BaseModel):
    category_id: UUID | None = None
    discord_guild_id: str = Field(min_length=1, max_length=64)
    discord_channel_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    # If omitted, the authenticated caller becomes the ticket's opener —
    # set this when a staff member is opening a ticket on behalf of a
    # Discord user who isn't the one calling this endpoint.
    opener_discord_user_id: str | None = None


class CloseTicketRequest(BaseModel):
    # If omitted, the authenticated caller is recorded as having closed it.
    closed_by_discord_user_id: str | None = None


class ClaimTicketRequest(BaseModel):
    # If omitted, the authenticated caller becomes the claimant.
    claimed_by_discord_user_id: str | None = None


class TransferTicketRequest(BaseModel):
    new_claimant_discord_user_id: str = Field(min_length=1, max_length=64)


class CreateTicketMessageRequest(BaseModel):
    body: TicketMessageBody
    is_internal: bool = False


class CreateTicketMessageViaBotRequest(BaseModel):
    body: TicketMessageBody
    author_discord_user_id: str = Field(min_length=1, max_length=64)
    discord_message_id: str = Field(min_length=1, max_length=64)
    is_internal: bool = False
    # Discord's own send time, sent when a message is replayed after an outage so the
    # transcript keeps its order. Timezone-aware; bounded server-side.
    sent_at: datetime | None = None


class OpenTicketSyncStateResponse(BaseModel):
    ticket_id: UUID
    discord_channel_id: str
    last_discord_message_id: str | None


_DISCORD_ID = r"^[0-9]{1,20}$"


class ArchivedIdsRequest(BaseModel):
    """One page of a channel's history (Discord returns 100 messages per page)."""

    message_ids: list[Annotated[str, Field(pattern=_DISCORD_ID)]] = Field(default_factory=list, max_length=100)
    attachment_ids: list[Annotated[str, Field(pattern=_DISCORD_ID)]] = Field(default_factory=list, max_length=1000)


class ArchivedIdsResponse(BaseModel):
    message_ids: list[str]
    attachment_ids: list[str]


class TicketResponse(BaseModel):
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


class TicketTimelineEntryResponse(BaseModel):
    occurred_at: datetime
    action: str
    actor_user_id: UUID | None
    details: dict


class SetTicketPriorityRequest(BaseModel):
    priority: Literal["low", "normal", "high", "urgent"]


class EscalateTicketRequest(BaseModel):
    to_user_id: UUID
    reason: str = Field(min_length=1, max_length=500)


class TicketMessageResponse(BaseModel):
    id: UUID
    org_id: UUID
    ticket_id: UUID
    body: str
    author_discord_user_id: str | None
    author_user_id: UUID | None
    discord_message_id: str | None
    is_internal: bool
    created_at: datetime
    # Website replies: "pending" (on its way to Discord), "sent", or "failed". None otherwise.
    delivery_status: str | None = None


class ClaimReplyDeliveriesRequest(BaseModel):
    discord_guild_ids: list[str] = Field(default_factory=list, max_length=200)


class ReplyDeliveryResponse(BaseModel):
    message_id: UUID
    ticket_id: UUID
    discord_channel_id: str
    body: str
    author_name: str


class ConfirmReplyDeliveryRequest(BaseModel):
    discord_message_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9]+$")


class TicketAttachmentResponse(BaseModel):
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


# --- Dashboard (Phase 2A) ---------------------------------------------------
#
# Deliberately lighter than TicketResponse: a dashboard table row has no use
# for internal GuildDesk user-id cross-references (opener_user_id/
# closed_by_user_id) or fields already implied by dashboard context
# (org_id/discord_guild_id — the caller is already scoped to one org). The
# single-ticket detail endpoint keeps returning the fuller TicketResponse;
# this is the list endpoint's own shape, not a replacement.


class TicketListItemResponse(BaseModel):
    id: UUID
    category_id: UUID | None
    ticket_number: int
    title: str
    status: str
    discord_channel_id: str
    opener_discord_user_id: str | None
    claimed_by_discord_user_id: str | None
    created_at: datetime
    closed_at: datetime | None
    priority: str = "normal"
    escalated_to_user_id: UUID | None = None


# --- Bot-facing -----------------------------------------------------------


class CreateTicketViaBotRequest(BaseModel):
    category_id: UUID
    discord_guild_id: str = Field(min_length=1, max_length=64)
    discord_channel_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    opener_discord_user_id: str = Field(min_length=1, max_length=64)


class ClaimTicketViaBotRequest(BaseModel):
    claimant_discord_user_id: str = Field(min_length=1, max_length=64)


class TransferTicketViaBotRequest(BaseModel):
    new_claimant_discord_user_id: str = Field(min_length=1, max_length=64)


class ResolveTicketViaBotRequest(BaseModel):
    resolved_by_discord_user_id: str = Field(min_length=1, max_length=64)


class CloseTicketViaBotRequest(BaseModel):
    closed_by_discord_user_id: str = Field(min_length=1, max_length=64)


# --- Ticket Categories ------------------------------------------------------


class CreateTicketCategoryRequest(BaseModel):
    discord_guild_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    discord_category_channel_id: str = Field(min_length=1, max_length=64)
    staff_discord_role_ids: list[str] = Field(default_factory=list)


class UpdateTicketCategoryRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None
    # The version the page loaded; a stale edit gets 409. Optional for older clients.
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _at_least_one_change(self) -> "UpdateTicketCategoryRequest":
        if self.name is None and self.is_active is None:
            raise ValueError("Provide name and/or is_active")
        if self.name is not None and not self.name.strip():
            raise ValueError("name must not be blank")
        return self


class TicketCategoryResponse(BaseModel):
    id: UUID
    org_id: UUID
    discord_guild_id: str
    name: str
    discord_category_channel_id: str
    staff_discord_role_ids: list[str]
    is_active: bool
    version: int = 1
