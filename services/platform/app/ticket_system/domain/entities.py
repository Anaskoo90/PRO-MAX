"""
Ticket System domain entities.

Ticket is the aggregate root (EventRecordingMixin). Phase 1A shipped a
narrow OPEN/CLOSED vocabulary; Phase 1B adds CLAIMED plus claim/unclaim/
transfer as new methods on this same class — the same "grow the entity as
the feature grows" discipline continues (see Alembic migration 0009's
docstring for the matching schema change).

TicketCategory is a separate, much simpler aggregate: the Discord "panel
button" configuration for one category of ticket within one guild. It has
no events of its own (nothing yet reacts to category changes) — same
convention as EmailVerificationToken/PasswordResetToken, a plain entity
with lifecycle managed entirely by its own application service.

Plain Python classes, not pydantic/SQLAlchemy models — same dependency
rule as every other context (ADR-005..009): domain depends only on
shared_kernel/events.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from app.platform_core.events.domain_event import EventRecordingMixin
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow
from app.ticket_system.domain.events import (
    TicketClaimed,
    TicketClosed,
    TicketReopened,
    TicketResolved,
    TicketOpened,
    TicketTransferred,
    TicketUnclaimed,
)
from app.ticket_system.domain.exceptions import (
    ClosedTicketChangeError,
    InvalidEscalationError,
    InvalidTicketTransitionError,
)
from app.ticket_system.domain.value_objects import TicketActor


class TicketPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


ESCALATION_REASON_MAX = 500


class TicketStatus(StrEnum):
    OPEN = "open"
    CLAIMED = "claimed"
    # Staff marked it solved; the channel stays open so the customer can confirm. From here a
    # ticket is closed, or reopened (back to claimed if someone had it, else open).
    RESOLVED = "resolved"
    CLOSED = "closed"


DELIVERY_PENDING = "pending"
DELIVERY_SENT = "sent"
DELIVERY_FAILED = "failed"


class TicketMessage:
    """An immutable message in a ticket conversation.

    Message bodies are deliberately kept out of audit metadata.  The
    optional Discord message id gives the bot ingestion path an idempotency
    key, since Discord events and HTTP retries can both be delivered more
    than once.
    """

    def __init__(
        self,
        *,
        id: EntityId,
        org_id: OrgId,
        ticket_id: EntityId,
        body: str,
        author_discord_user_id: str | None = None,
        author_user_id: UserId | None = None,
        discord_message_id: str | None = None,
        is_internal: bool = False,
        created_at: datetime | None = None,
        delivery_status: str | None = None,
        delivered_at: datetime | None = None,
    ) -> None:
        if author_discord_user_id is None and author_user_id is None:
            raise ValueError(
                "TicketMessage requires at least one author identity"
            )
        normalized_body = body.strip()
        if not normalized_body:
            raise ValueError("Ticket message body must not be empty")
        if len(normalized_body) > 10_000:
            raise ValueError("Ticket message body must not exceed 10000 characters")

        self.id = id
        self.org_id = org_id
        self.ticket_id = ticket_id
        self.body = normalized_body
        self.author_discord_user_id = author_discord_user_id
        self.author_user_id = author_user_id
        self.discord_message_id = discord_message_id
        self.is_internal = is_internal
        self.created_at = created_at or utcnow()
        # Replies written on the website travel to the Discord channel through the bot:
        # "pending" until it posts them, then "sent" (or "failed" after repeated attempts).
        # None for messages that came from Discord and for internal notes.
        self.delivery_status = delivery_status
        self.delivered_at = delivered_at

    @classmethod
    def create(
        cls,
        *,
        org_id: OrgId,
        ticket_id: EntityId,
        body: str,
        author: TicketActor,
        discord_message_id: str | None = None,
        is_internal: bool = False,
        created_at: datetime | None = None,
        deliver_to_discord: bool = False,
    ) -> TicketMessage:
        return cls(
            id=EntityId(new_uuid7()),
            org_id=org_id,
            ticket_id=ticket_id,
            body=body,
            author_discord_user_id=author.discord_user_id,
            delivery_status=DELIVERY_PENDING if deliver_to_discord and not is_internal else None,
            author_user_id=author.user_id,
            discord_message_id=discord_message_id,
            is_internal=is_internal,
            created_at=created_at,
        )


class TicketAttachment:
    """Metadata for a private object stored by the configured file provider."""

    def __init__(
        self,
        *,
        id: EntityId,
        org_id: OrgId,
        ticket_id: EntityId,
        storage_key: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        sha256: str,
        uploaded_by_user_id: UserId | None = None,
        uploaded_by_discord_user_id: str | None = None,
        discord_attachment_id: str | None = None,
        created_at: datetime | None = None,
    ) -> None:
        if uploaded_by_user_id is None and uploaded_by_discord_user_id is None:
            raise ValueError("TicketAttachment requires an uploader identity")
        if len(sha256) != 64 or any(
            character not in "0123456789abcdef" for character in sha256
        ):
            raise ValueError("TicketAttachment requires a lowercase SHA-256 digest")
        self.id = id
        self.org_id = org_id
        self.ticket_id = ticket_id
        self.storage_key = storage_key
        self.filename = filename
        self.content_type = content_type
        self.size_bytes = size_bytes
        self.sha256 = sha256
        self.uploaded_by_user_id = uploaded_by_user_id
        self.uploaded_by_discord_user_id = uploaded_by_discord_user_id
        self.discord_attachment_id = discord_attachment_id
        self.created_at = created_at or utcnow()

    @classmethod
    def create(
        cls,
        *,
        org_id: OrgId,
        ticket_id: EntityId,
        storage_key: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        sha256: str,
        uploader: TicketActor,
        discord_attachment_id: str | None = None,
    ) -> TicketAttachment:
        return cls(
            id=EntityId(new_uuid7()),
            org_id=org_id,
            ticket_id=ticket_id,
            storage_key=storage_key,
            filename=filename,
            content_type=content_type,
            size_bytes=size_bytes,
            sha256=sha256,
            uploaded_by_user_id=uploader.user_id,
            uploaded_by_discord_user_id=uploader.discord_user_id,
            discord_attachment_id=discord_attachment_id,
        )


class Ticket(EventRecordingMixin):
    def __init__(
        self,
        *,
        id: EntityId,
        org_id: OrgId,
        category_id: EntityId | None,
        discord_guild_id: str,
        ticket_number: int,
        discord_channel_id: str,
        title: str,
        status: TicketStatus,
        opener_discord_user_id: str | None = None,
        opener_user_id: UserId | None = None,
        claimed_by_discord_user_id: str | None = None,
        claimed_by_user_id: UserId | None = None,
        closed_at: datetime | None = None,
        closed_by_discord_user_id: str | None = None,
        closed_by_user_id: UserId | None = None,
        created_at: datetime | None = None,
        resolved_at: datetime | None = None,
        resolved_by_discord_user_id: str | None = None,
        resolved_by_user_id: UserId | None = None,
        priority: TicketPriority = TicketPriority.NORMAL,
        escalated_at: datetime | None = None,
        escalated_by_user_id: UserId | None = None,
        escalated_to_user_id: UserId | None = None,
        escalation_reason: str | None = None,
        version: int = 1,
    ) -> None:
        super().__init__()
        self.id = id
        self.org_id = org_id
        self.category_id = category_id
        self.discord_guild_id = discord_guild_id
        self.ticket_number = ticket_number
        self.discord_channel_id = discord_channel_id
        self.title = title
        self.status = status
        self.opener_discord_user_id = opener_discord_user_id
        self.opener_user_id = opener_user_id
        self.claimed_by_discord_user_id = claimed_by_discord_user_id
        self.claimed_by_user_id = claimed_by_user_id
        self.closed_at = closed_at
        self.closed_by_discord_user_id = closed_by_discord_user_id
        self.closed_by_user_id = closed_by_user_id
        self.resolved_at = resolved_at
        self.resolved_by_discord_user_id = resolved_by_discord_user_id
        self.resolved_by_user_id = resolved_by_user_id
        self.priority = priority
        # An escalation hands the ticket to a particular member's attention (with a reason)
        # until they, or a manager, mark it handled.
        self.escalated_at = escalated_at
        self.escalated_by_user_id = escalated_by_user_id
        self.escalated_to_user_id = escalated_to_user_id
        self.escalation_reason = escalation_reason
        # Phase 2A: needed for the dashboard's sort-by/display-creation-date
        # requirement — not generic bookkeeping, an actual, present need
        # (same reasoning GuildLink.linked_at / Session.created_at already
        # set this kind of timestamp explicitly in create() rather than
        # relying solely on the ORM's server_default).
        self.created_at = created_at or utcnow()
        self.version = version

    @classmethod
    def create(
        cls,
        *,
        org_id: OrgId,
        discord_guild_id: str,
        ticket_number: int,
        discord_channel_id: str,
        title: str,
        opener: TicketActor,
        category_id: EntityId | None = None,
    ) -> Ticket:
        # No "at least one identity set" check here: TicketActor's own
        # __post_init__ already guarantees that for every instance that
        # exists, so a second check here would be unreachable.
        ticket = cls(
            id=EntityId(new_uuid7()),
            org_id=org_id,
            category_id=category_id,
            discord_guild_id=discord_guild_id,
            ticket_number=ticket_number,
            discord_channel_id=discord_channel_id,
            title=title,
            status=TicketStatus.OPEN,
            opener_discord_user_id=opener.discord_user_id,
            opener_user_id=opener.user_id,
        )
        ticket.record_event(
            TicketOpened(
                aggregate_id=ticket.id, org_id=org_id, discord_guild_id=discord_guild_id,
                ticket_number=ticket_number, category_id=category_id,
            )
        )
        return ticket

    def is_open(self) -> bool:
        return self.status == TicketStatus.OPEN

    def is_claimed(self) -> bool:
        return self.status == TicketStatus.CLAIMED

    def claim(self, *, claimant: TicketActor) -> None:
        if self.status != TicketStatus.OPEN:
            raise InvalidTicketTransitionError(self.status.value, TicketStatus.CLAIMED.value)

        self.status = TicketStatus.CLAIMED
        self.claimed_by_discord_user_id = claimant.discord_user_id
        self.claimed_by_user_id = claimant.user_id
        self.record_event(
            TicketClaimed(aggregate_id=self.id, org_id=self.org_id, claimed_by_discord_user_id=claimant.discord_user_id)
        )

    def unclaim(self) -> None:
        if self.status != TicketStatus.CLAIMED:
            raise InvalidTicketTransitionError(self.status.value, TicketStatus.OPEN.value)

        self.status = TicketStatus.OPEN
        self.claimed_by_discord_user_id = None
        self.claimed_by_user_id = None
        self.record_event(TicketUnclaimed(aggregate_id=self.id, org_id=self.org_id))

    def transfer(self, *, new_claimant: TicketActor) -> None:
        """Reassigns an already-claimed ticket to someone else. An
        unclaimed ticket has no one to transfer *from* — use claim()
        instead, same reasoning as Discord Integration's relink() only
        being reachable from a revoked (not never-linked) GuildLink."""
        if self.status != TicketStatus.CLAIMED:
            raise InvalidTicketTransitionError(self.status.value, TicketStatus.CLAIMED.value)

        self.claimed_by_discord_user_id = new_claimant.discord_user_id
        self.claimed_by_user_id = new_claimant.user_id
        self.record_event(
            TicketTransferred(
                aggregate_id=self.id, org_id=self.org_id, claimed_by_discord_user_id=new_claimant.discord_user_id,
            )
        )

    def resolve(self, *, actor: TicketActor) -> None:
        """Mark solved. Allowed from open or claimed; the claimant (if any) is kept."""
        if self.status not in (TicketStatus.OPEN, TicketStatus.CLAIMED):
            raise InvalidTicketTransitionError(self.status.value, TicketStatus.RESOLVED.value)
        self.status = TicketStatus.RESOLVED
        self.resolved_at = utcnow()
        self.resolved_by_discord_user_id = actor.discord_user_id
        self.resolved_by_user_id = actor.user_id
        self.record_event(TicketResolved(aggregate_id=self.id, org_id=self.org_id))

    def reopen(self) -> None:
        """Undo a resolve or a close: back to claimed if someone still holds it, else open.
        The ticket keeps its Discord channel (the bot renames it back and unlocks it)."""
        if self.status not in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            raise InvalidTicketTransitionError(self.status.value, TicketStatus.OPEN.value)
        has_claimant = bool(self.claimed_by_discord_user_id or self.claimed_by_user_id)
        self.status = TicketStatus.CLAIMED if has_claimant else TicketStatus.OPEN
        self.closed_at = None
        self.closed_by_discord_user_id = None
        self.closed_by_user_id = None
        self.resolved_at = None
        self.resolved_by_discord_user_id = None
        self.resolved_by_user_id = None
        self.record_event(TicketReopened(aggregate_id=self.id, org_id=self.org_id))

    def set_priority(self, priority: TicketPriority) -> bool:
        """Change how urgent the ticket is. Returns False when it already had that priority."""
        self._refuse_if_closed()
        if self.priority == priority:
            return False
        self.priority = priority
        return True

    def escalate(self, *, by_user_id: UserId, to_user_id: UserId, reason: str) -> None:
        """Ask another member to look at this ticket. A new escalation replaces an earlier one."""
        self._refuse_if_closed()
        reason = reason.strip()
        if not reason or len(reason) > ESCALATION_REASON_MAX:
            raise InvalidEscalationError(f"Say why, in 1-{ESCALATION_REASON_MAX} characters")
        if to_user_id == by_user_id:
            raise InvalidEscalationError("Escalate to someone other than yourself")
        self.escalated_at = utcnow()
        self.escalated_by_user_id = by_user_id
        self.escalated_to_user_id = to_user_id
        self.escalation_reason = reason

    def clear_escalation(self) -> None:
        """The escalation was dealt with."""
        if self.escalated_at is None:
            raise InvalidEscalationError("This ticket isn't escalated")
        self.escalated_at = None
        self.escalated_by_user_id = None
        self.escalated_to_user_id = None
        self.escalation_reason = None

    def _refuse_if_closed(self) -> None:
        if self.status == TicketStatus.CLOSED:
            raise ClosedTicketChangeError()

    def close(self, *, actor: TicketActor) -> None:
        if self.status == TicketStatus.CLOSED:
            raise InvalidTicketTransitionError(self.status.value, TicketStatus.CLOSED.value)

        self.status = TicketStatus.CLOSED
        self.closed_at = utcnow()
        self.closed_by_discord_user_id = actor.discord_user_id
        self.closed_by_user_id = actor.user_id
        self.record_event(TicketClosed(aggregate_id=self.id, org_id=self.org_id))


class TicketCategory(EventRecordingMixin):
    """The Discord "panel button" configuration for one category of ticket
    within one guild — deliberately minimal for Phase 1B: no per-category
    form (TicketTemplate) or SLA/module settings yet, those are later-
    phase additions once something actually reads them."""

    def __init__(
        self,
        *,
        id: EntityId,
        org_id: OrgId,
        discord_guild_id: str,
        name: str,
        discord_category_channel_id: str,
        staff_discord_role_ids: list[str],
        is_active: bool = True,
        version: int = 1,
    ) -> None:
        super().__init__()
        self.id = id
        self.org_id = org_id
        self.discord_guild_id = discord_guild_id
        self.name = name
        self.discord_category_channel_id = discord_category_channel_id
        self.staff_discord_role_ids = staff_discord_role_ids
        self.is_active = is_active
        self.version = version

    @classmethod
    def create(
        cls,
        *,
        org_id: OrgId,
        discord_guild_id: str,
        name: str,
        discord_category_channel_id: str,
        staff_discord_role_ids: list[str],
    ) -> TicketCategory:
        return cls(
            id=EntityId(new_uuid7()),
            org_id=org_id,
            discord_guild_id=discord_guild_id,
            name=name,
            discord_category_channel_id=discord_category_channel_id,
            staff_discord_role_ids=staff_discord_role_ids,
        )

    def rename(self, name: str) -> None:
        name = name.strip()
        if not name:
            raise ValueError("A ticket category needs a name")
        self.name = name

    def set_active(self, active: bool) -> None:
        self.is_active = active
