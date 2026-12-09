"""
Self-service email change, in two steps.

1. ``request_change`` - the signed-in user asks for a new address and confirms
   their current password. The address must be valid, different, and not used by
   another account in the same organization. A single-use token (only its hash is
   stored) is sent to the NEW address; the OLD address is told a change was
   requested. Nothing about the account changes yet.
2. ``confirm_change`` - the same signed-in user presents the token. The token
   must belong to that user, be unexpired and unused; uniqueness is re-checked
   and finally enforced by the (org_id, email) unique index. The email changes,
   every other login of the account ends (as after a password change), and the
   old address is told the change happened.

Both steps act only on the caller's own account in the caller's own organization:
the user and organization come from the access token, never from the request.
"""

from __future__ import annotations

import secrets

from app.identity.application import audit_events
from app.identity.application.dtos import UserProfileDTO, user_to_profile_dto
from app.identity.application.password_management import REAUTH_SCOPE
from app.identity.application.security import BruteForceGuard
from app.identity.application.session_invalidation import end_other_logins
from app.identity.domain.audit import AuditEventCategory
from app.identity.domain.entities import EmailChangeRequest
from app.identity.domain.exceptions import (
    CurrentPasswordIncorrectError,
    EmailAlreadyInUseError,
    EmailUnchangedError,
    InvalidEmailValueError,
    InvalidTokenError,
    TokenAlreadyUsedError,
    TokenExpiredError,
    UserNotFoundError,
)
from app.identity.domain.value_objects import Email, InvalidEmailError
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.events.integration_event import append_domain_events_to_outbox
from app.platform_core.logging.logger import get_logger
from app.platform_core.notifications.dispatcher import (
    NoProviderRegisteredError,
    NotificationChannel,
    NotificationDispatcher,
    NotificationRequest,
)
from app.platform_core.notifications.email_provider import EmailSendError
from app.platform_core.security.hashing import PasswordHashingService, hash_for_lookup
from app.platform_core.shared_kernel.types import EntityId, OrgId

_logger = get_logger("identity.email_change")

_TOKEN_KIND = "Email change"


class EmailChangeService:
    def __init__(
        self,
        *,
        uow_factory,
        password_hasher: PasswordHashingService,
        notification_dispatcher: NotificationDispatcher,
        dispatcher: EventDispatcher,
        token_pepper: str,
        confirmation_link_base_url: str = "https://app.guilddesk.local/settings",
        reauth_guard: BruteForceGuard | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._password_hasher = password_hasher
        self._notification_dispatcher = notification_dispatcher
        self._dispatcher = dispatcher
        self._token_pepper = token_pepper
        self._confirmation_link_base_url = confirmation_link_base_url
        self._reauth_guard = reauth_guard

    async def request_change(
        self, *, user_id: EntityId, current_password: str, new_email: str
    ) -> None:
        try:
            requested = Email(new_email)
        except (InvalidEmailError, AttributeError, TypeError) as exc:
            raise InvalidEmailValueError() from exc
        if self._reauth_guard is not None:
            await self._reauth_guard.check(ip_address=str(user_id), scope=REAUTH_SCOPE)

        raw_token = secrets.token_urlsafe(32)
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            if not self._password_hasher.verify(current_password, user.password_hash):
                raise CurrentPasswordIncorrectError()
            if requested == user.email:
                raise EmailUnchangedError()
            holder = await uow.users.get_by_email(OrgId(user.org_id), requested.value)
            if holder is not None:
                raise EmailAlreadyInUseError()
            await uow.email_change_requests.invalidate_outstanding_for_user(user.id)
            await uow.email_change_requests.add(
                EmailChangeRequest.create(
                    user_id=user.id,
                    new_email=requested,
                    token_hash=hash_for_lookup(raw_token, secret_pepper=self._token_pepper),
                )
            )
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.USER_CHANGE,
                action="email_change_requested", actor_user_id=user.id, resource_type="user",
                resource_id=user.id,
                metadata={"new_email": audit_events.mask_email(requested.value)},
            )
            await uow.commit()
            org_id, old_email = OrgId(user.org_id), str(user.email)

        await self._send(
            org_id=org_id,
            user_id=user_id,
            recipient=requested.value,
            subject="Confirm your new GuildDesk email address",
            body=(
                "Someone (hopefully you) asked to use this address for a GuildDesk account. "
                "To confirm, sign in and open this link within 24 hours:\n"
                f"{self._confirmation_link_base_url}?email_change_token={raw_token}"
            ),
        )
        await self._send(
            org_id=org_id,
            user_id=user_id,
            recipient=old_email,
            subject="Your GuildDesk email address is about to change",
            body=(
                "A change of the email address on your GuildDesk account was requested. "
                "It takes effect only after it is confirmed from the new address. "
                "If this wasn't you, change your password now."
            ),
        )

    async def confirm_change(
        self, *, user_id: EntityId, raw_token: str, current_session_id: EntityId | None
    ) -> UserProfileDTO:
        token_hash = hash_for_lookup(raw_token, secret_pepper=self._token_pepper)
        async with self._uow_factory() as uow:
            request = await uow.email_change_requests.get_by_token_hash(token_hash)
            # A token issued to another user is reported exactly like an unknown one.
            if request is None or request.user_id != user_id:
                raise InvalidTokenError(_TOKEN_KIND)
            if request.is_consumed():
                raise TokenAlreadyUsedError(_TOKEN_KIND)
            if request.is_expired():
                raise TokenExpiredError(_TOKEN_KIND)
            # Lock the user row first (same order as a password change), then claim the
            # request atomically: of two concurrent confirmations exactly one proceeds.
            user = await uow.users.get_by_id_for_update(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            if await uow.email_change_requests.consume(request.id) is None:
                raise TokenAlreadyUsedError(_TOKEN_KIND)
            holder = await uow.users.get_by_email(OrgId(user.org_id), request.new_email.value)
            if holder is not None and holder.id != user.id:
                raise EmailAlreadyInUseError()

            old_email = str(user.email)
            user.change_email(request.new_email)
            await uow.users.update_identity(user)  # the unique index decides races
            await end_other_logins(
                uow, user=user, current_session_id=current_session_id, reason="email_change"
            )
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.USER_CHANGE,
                action="email_changed", actor_user_id=user.id, resource_type="user",
                resource_id=user.id,
                metadata={
                    "old_email": audit_events.mask_email(old_email),
                    "new_email": audit_events.mask_email(str(user.email)),
                },
            )
            events = user.pull_domain_events()
            await append_domain_events_to_outbox(uow.outbox, events, org_id=user.org_id)
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            profile = user_to_profile_dto(user)

        await self._send(
            org_id=OrgId(user.org_id),
            user_id=user_id,
            recipient=old_email,
            subject="Your GuildDesk email address was changed",
            body=(
                "The email address on your GuildDesk account was changed, and every other "
                "signed-in device was signed out. If this wasn't you, contact your "
                "organization's administrator immediately."
            ),
        )
        return profile

    async def _send(
        self, *, org_id: OrgId, user_id: EntityId, recipient: str, subject: str, body: str
    ) -> None:
        """Delivery problems never undo a committed change; they are logged without
        the address or the token."""
        try:
            await self._notification_dispatcher.dispatch(
                NotificationRequest(
                    org_id=org_id,
                    channel=NotificationChannel.EMAIL,
                    recipient=recipient,
                    recipient_user_id=user_id,
                    subject=subject,
                    body=body,
                )
            )
        except NoProviderRegisteredError:
            await _logger.awarning(
                "email_change_notification_skipped_no_provider", user_id=str(user_id)
            )
        except EmailSendError as exc:
            await _logger.awarning(
                "email_change_notification_failed",
                user_id=str(user_id),
                error_type=type(exc).__name__,
            )
