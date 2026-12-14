"""
Email Verification submodule: verification tokens, workflow, resend,
expiration rules.

Subscribes to UserRegistered (dispatched by UserManagementService) rather
than being called directly — wired in composition.py. This is also why the
handler is named on_user_registered instead of a command-style name: it's
an event subscriber, not a caller-invoked command.
"""

from __future__ import annotations

import secrets

from app.identity.application import audit_events
from app.identity.application.security import RecoveryRequestLimiter
from app.identity.domain.audit import AuditEventCategory
from app.identity.domain.entities import EmailVerificationToken, UserStatus
from app.identity.domain.events import UserRegistered
from app.identity.domain.exceptions import (
    InvalidTokenError,
    TokenAlreadyUsedError,
    TokenExpiredError,
    UserNotFoundError,
)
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
from app.platform_core.security.hashing import hash_for_lookup
from app.platform_core.shared_kernel.types import EntityId, OrgId

_logger = get_logger("identity.email_verification")

class EmailVerificationService:
    def __init__(
        self,
        *,
        uow_factory,
        notification_dispatcher: NotificationDispatcher,
        dispatcher: EventDispatcher,
        token_pepper: str,
        verification_link_base_url: str = "https://app.guilddesk.local/verify-email",
        recovery_limiter: RecoveryRequestLimiter | None = None,
        sign_in_url: str = "https://app.guilddesk.local/login",
    ) -> None:
        self._recovery_limiter = recovery_limiter
        self._sign_in_url = sign_in_url
        self._uow_factory = uow_factory
        self._notification_dispatcher = notification_dispatcher
        self._dispatcher = dispatcher
        self._token_pepper = token_pepper
        self._verification_link_base_url = verification_link_base_url

    async def on_user_registered(self, event: UserRegistered) -> None:
        # Someone who joined by accepting an emailed invitation (or through a provider's verified
        # email) is already verified when this runs: sending them a "verify your email" link too
        # would only confuse them and leave a needless live token behind.
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(EntityId(event.aggregate_id))
        if user is None or user.status != UserStatus.PENDING_VERIFICATION:
            return
        await self.send_verification(
            user_id=EntityId(event.aggregate_id), org_id=OrgId(event.org_id), email=event.email
        )

    async def send_verification(self, *, user_id: EntityId, org_id: OrgId, email: str) -> None:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_for_lookup(raw_token, secret_pepper=self._token_pepper)

        async with self._uow_factory() as uow:
            await uow.email_verification_tokens.invalidate_outstanding_for_user(user_id)
            await uow.email_verification_tokens.add(
                EmailVerificationToken.create(user_id=user_id, token_hash=token_hash)
            )
            await audit_events.record(
                uow, org_id=org_id, category=AuditEventCategory.USER_CHANGE,
                action="email_verification_sent", actor_user_id=None, resource_type="user",
                resource_id=user_id,
            )
            await uow.commit()

        try:
            await self._notification_dispatcher.dispatch(
                NotificationRequest(
                    org_id=org_id,
                    channel=NotificationChannel.EMAIL,
                    recipient=email,
                    recipient_user_id=user_id,
                    subject="Verify your GuildDesk email address",
                    body=f"{self._verification_link_base_url}?token={raw_token}",
                )
            )
        except NoProviderRegisteredError:
            # No email provider is wired in this environment yet (a real
            # SES/SendGrid/etc. integration is a deployment-time decision,
            # not made in platform_core — see EmailProvider's docstring).
            # The verification token is already persisted and resend_verification
            # exists for when a provider is configured, so this must not fail
            # the registration request that triggered it.
            await _logger.awarning(
                "email_verification_send_skipped_no_provider", user_id=str(user_id)
            )
        except EmailSendError as exc:
            await _logger.awarning(
                "email_verification_delivery_failed",
                user_id=str(user_id),
                error_type=type(exc).__name__,
            )

    async def resend_verification(self, *, user_id: EntityId) -> None:
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
        await self.send_verification(user_id=user.id, org_id=user.org_id, email=str(user.email))

    async def request_verification_email(
        self, *, org_slug: str, email: str, ip_address: str
    ) -> None:
        """Public "resend the verification email" for someone who cannot sign in yet
        (login is refused until the address is verified, and the signed-in resend needs a
        login). Always completes the same way: it never says whether the organization or
        account exists or is already verified. A new link is sent only to an account that
        is still pending verification, and only to that account's own address."""
        if self._recovery_limiter is not None:
            await self._recovery_limiter.check(
                scope="verify_resend", org_key=org_slug, email=email, ip_address=ip_address
            )
        async with self._uow_factory() as uow:
            org = await uow.organizations.get_by_slug(org_slug.strip().lower())
            user = await uow.users.get_by_email(org.id, email.strip().lower()) if org else None
        if user is None or user.status != UserStatus.PENDING_VERIFICATION:
            return
        await self.send_verification(user_id=user.id, org_id=user.org_id, email=str(user.email))

    async def send_sign_in_options(self, *, email: str, ip_address: str) -> None:
        """"Forgot your organization?": emails, to this address only, the organizations it can
        sign in to. Always completes the same way, so the caller learns nothing about which
        accounts or organizations exist; only the mailbox owner sees the list."""
        normalized = email.strip().lower()
        if self._recovery_limiter is not None:
            await self._recovery_limiter.check(
                scope="find_org", org_key="*", email=normalized, ip_address=ip_address
            )
        async with self._uow_factory() as uow:
            options = await uow.users.list_sign_in_options_for_email(normalized)
        if not options:
            return
        lines = []
        for option in options:
            notes = []
            if option.user.status == UserStatus.PENDING_VERIFICATION:
                notes.append("email not verified yet")
            if option.org_status != "active":
                notes.append(f"organization {option.org_status}")
            suffix = f" ({'; '.join(notes)})" if notes else ""
            lines.append(
                f"- {option.org_name}: enter \"{option.org_slug}\" as the organization{suffix}"
            )
        body = (
            "You asked which GuildDesk organizations this email address can sign in to:\n\n"
            + "\n".join(lines)
            + f"\n\nSign in at {self._sign_in_url}\n"
            "If an account still needs its email verified, choose \"Didn't get the verification "
            "email?\" on the sign-in page. If you did not ask for this, you can ignore this email."
        )
        first = options[0]
        try:
            await self._notification_dispatcher.dispatch(
                NotificationRequest(
                    org_id=first.user.org_id,
                    channel=NotificationChannel.EMAIL,
                    recipient=normalized,
                    recipient_user_id=first.user.id,
                    subject="Your GuildDesk organizations",
                    body=body,
                )
            )
        except (NoProviderRegisteredError, EmailSendError) as exc:
            # Same response either way: a delivery failure must not reveal that accounts exist.
            await _logger.awarning("sign_in_options_delivery_failed", error_type=type(exc).__name__)

    async def verify_email(self, *, raw_token: str) -> None:
        token_hash = hash_for_lookup(raw_token, secret_pepper=self._token_pepper)
        async with self._uow_factory() as uow:
            token = await uow.email_verification_tokens.get_by_token_hash(token_hash)
            if token is None:
                raise InvalidTokenError("email_verification")
            if token.is_consumed():
                raise TokenAlreadyUsedError("email_verification")
            if token.is_expired():
                raise TokenExpiredError("email_verification")
            # Atomic consumption (review finding C11).
            consumed_at = await uow.email_verification_tokens.consume(token.id)
            if consumed_at is None:
                if token.is_expired():
                    raise TokenExpiredError("email_verification")
                raise TokenAlreadyUsedError("email_verification")
            token.consumed_at = consumed_at

            user = await uow.users.get_by_id(token.user_id)
            if user is None:
                raise UserNotFoundError(token.user_id)

            user.verify_email()
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.USER_CHANGE,
                action="email_verified", actor_user_id=user.id, resource_type="user",
                resource_id=user.id,
            )
            await uow.users.update(user)
            events = user.pull_domain_events()
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
