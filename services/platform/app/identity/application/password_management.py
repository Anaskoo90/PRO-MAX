"""
Password Management submodule: hashing (delegates to
platform_core.security.hashing), policies (delegates to
platform_core.security.password_policy), reset, change, history,
expiration.

Password hashing and policy enforcement are deliberately *not*
reimplemented here — they're platform_core concerns reused as-is, per the
"extend an existing shared mechanism rather than invent a parallel one"
discipline. This module only adds what's genuinely Identity-specific:
reset-token workflow, reuse-history checks, and expiration.
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from app.identity.application import audit_events
from app.identity.application.security import BruteForceGuard, RecoveryRequestLimiter
from app.identity.application.session_invalidation import end_other_logins
from app.identity.domain.audit import AuditEventCategory
from app.identity.domain.entities import PasswordHistoryEntry, PasswordResetToken
from app.identity.domain.events import PasswordResetRequested
from app.identity.domain.exceptions import (
    CurrentPasswordIncorrectError,
    InvalidTokenError,
    PasswordReuseError,
    TokenAlreadyUsedError,
    TokenExpiredError,
    UserNotFoundError,
    WeakPasswordError,
)
from app.identity.domain.specifications import PasswordReuseSpecification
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
from app.platform_core.security.password_policy import DEFAULT_PASSWORD_POLICY, PasswordPolicy
from app.platform_core.shared_kernel.types import EntityId, OrgId
from app.platform_core.shared_kernel.utils import utcnow

# Rate-limit key scope shared by every "confirm your current password" check.
REAUTH_SCOPE = "reauth"

_logger = get_logger("identity.password_management")
class PasswordManagementService:
    def __init__(
        self,
        *,
        uow_factory,
        password_hasher: PasswordHashingService,
        notification_dispatcher: NotificationDispatcher,
        dispatcher: EventDispatcher,
        token_pepper: str,
        password_policy: PasswordPolicy = DEFAULT_PASSWORD_POLICY,
        history_check_depth: int = 5,
        max_password_age: timedelta = timedelta(days=90),
        reset_link_base_url: str = "https://app.guilddesk.local/reset-password",
        reauth_guard: BruteForceGuard | None = None,
        recovery_limiter: RecoveryRequestLimiter | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        # Throttles current-password checks per user (a stolen access token must not
        # become an unlimited password-guessing oracle).
        self._reauth_guard = reauth_guard
        self._recovery_limiter = recovery_limiter
        self._password_hasher = password_hasher
        self._notification_dispatcher = notification_dispatcher
        self._dispatcher = dispatcher
        self._token_pepper = token_pepper
        self._password_policy = password_policy
        self._history_check_depth = history_check_depth
        self._max_password_age = max_password_age
        self._reset_link_base_url = reset_link_base_url

    async def _apply_new_password(self, uow, user, new_password: str) -> None:
        violations = self._password_policy.violations(new_password)
        if violations:
            raise WeakPasswordError(violations)

        history = await uow.password_history.recent_for_user(
            user.id, limit=self._history_check_depth
        )
        if PasswordReuseSpecification(self._password_hasher).is_satisfied_by(
            (new_password, history)
        ):
            raise PasswordReuseError()

        new_hash = self._password_hasher.hash(new_password)
        user.change_password(new_hash)
        await uow.users.update(user)
        await uow.password_history.add(
            PasswordHistoryEntry.create(user_id=user.id, password_hash=new_hash)
        )

    async def change_password(
        self,
        *,
        user_id: EntityId,
        current_password: str,
        new_password: str,
        current_session_id: EntityId | None = None,
    ) -> None:
        if self._reauth_guard is not None:
            await self._reauth_guard.check(ip_address=str(user_id), scope=REAUTH_SCOPE)
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            if not self._password_hasher.verify(current_password, user.password_hash):
                raise CurrentPasswordIncorrectError()
            # The history only holds earlier passwords once they were changed; an account
            # that never changed its password has none, so check the current one directly.
            if new_password == current_password:
                raise PasswordReuseError()

            await self._apply_new_password(uow, user, new_password)
            # Same transaction, after the user row update (its lock serializes with refresh).
            await end_other_logins(
                uow, user=user, current_session_id=current_session_id, reason="password_change"
            )
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="password_changed", actor_user_id=user.id, resource_type="user",
                resource_id=user.id,
            )
            events = user.pull_domain_events()
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)

    async def request_password_reset(
        self,
        *,
        email: str,
        org_id: OrgId | None = None,
        org_slug: str | None = None,
        ip_address: str | None = None,
    ) -> None:
        """Always completes without revealing whether the email is
        registered — the response is identical either way; only the side
        effect (an email being sent) differs. The organization is given by id or,
        from the sign-in page where people know only the slug, by slug."""
        if self._recovery_limiter is not None and ip_address is not None:
            await self._recovery_limiter.check(
                scope="password_reset",
                org_key=str(org_id) if org_id is not None else (org_slug or ""),
                email=email,
                ip_address=ip_address,
            )
        async with self._uow_factory() as uow:
            if org_id is None:
                org = await uow.organizations.get_by_slug((org_slug or "").strip().lower())
                if org is None:
                    return
                org_id = OrgId(org.id)
            user = await uow.users.get_by_email(org_id, email.strip().lower())
            if user is None:
                return

            raw_token = secrets.token_urlsafe(32)
            token_hash = hash_for_lookup(raw_token, secret_pepper=self._token_pepper)
            await uow.password_reset_tokens.invalidate_outstanding_for_user(user.id)
            await uow.password_reset_tokens.add(
                PasswordResetToken.create(user_id=user.id, token_hash=token_hash)
            )
            event = PasswordResetRequested(aggregate_id=user.id)
            # Only for an existing account (the caller's response is the same either way).
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="password_reset_requested", actor_user_id=None, resource_type="user",
                resource_id=user.id, ip_address=ip_address,
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                [event],
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch(event)

        try:
            await self._notification_dispatcher.dispatch(
                NotificationRequest(
                    org_id=org_id,
                    channel=NotificationChannel.EMAIL,
                    recipient=email,
                    recipient_user_id=user.id,
                    subject="Reset your GuildDesk password",
                    body=f"{self._reset_link_base_url}?token={raw_token}",
                )
            )
        except NoProviderRegisteredError:
            # Same situation as EmailVerificationService.send_verification:
            # no email provider is wired in this environment. The reset
            # token is already persisted, so this must not turn a request
            # that already succeeded into a 500 — and, just as importantly,
            # it must not let success/failure here leak whether the email
            # is registered (this method already returns identically for an
            # unregistered email via the early `return` above).
            await _logger.awarning("password_reset_send_skipped_no_provider", user_id=str(user.id))
        except EmailSendError as exc:
            # Delivery is intentionally best-effort after the token commit.
            # Returning differently here would expose whether an account
            # exists whenever the mail transport is unavailable.
            await _logger.awarning(
                "password_reset_delivery_failed",
                user_id=str(user.id),
                error_type=type(exc).__name__,
            )

    async def reset_password(self, *, raw_token: str, new_password: str) -> None:
        token_hash = hash_for_lookup(raw_token, secret_pepper=self._token_pepper)
        async with self._uow_factory() as uow:
            token = await uow.password_reset_tokens.get_by_token_hash(token_hash)
            if token is None:
                raise InvalidTokenError("password_reset")
            if token.is_consumed():
                raise TokenAlreadyUsedError("password_reset")
            if token.is_expired():
                raise TokenExpiredError("password_reset")
            # Atomic consumption (review finding C11): the read above may be stale; only the
            # request whose conditional UPDATE matches may go on.
            consumed_at = await uow.password_reset_tokens.consume(token.id)
            if consumed_at is None:
                if token.is_expired():
                    raise TokenExpiredError("password_reset")
                raise TokenAlreadyUsedError("password_reset")
            token.consumed_at = consumed_at

            user = await uow.users.get_by_id(token.user_id)
            if user is None:
                raise UserNotFoundError(token.user_id)

            await self._apply_new_password(uow, user, new_password)

            # Reset implies compromise-or-forgotten-credential recovery —
            # revoke every existing session so a leaked prior credential
            # can't keep an active session alive past the reset.
            # One statement, run while this transaction holds the user row lock taken by the
            # password update above: a rotation either committed before that lock (its successor
            # is visible here and revoked) or is waiting for it (it then finds its token revoked).
            await uow.sessions.revoke_all_for_user(user.id)
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="password_reset_completed", actor_user_id=user.id, resource_type="user",
                resource_id=user.id, metadata={"all_sessions_revoked": True},
            )

            events = user.pull_domain_events()
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)

    async def is_password_expired(self, *, user_id: EntityId) -> bool:
        async with self._uow_factory() as uow:
            history = await uow.password_history.recent_for_user(user_id, limit=1)
            if not history:
                return False
            return (utcnow() - history[0].created_at) > self._max_password_age
