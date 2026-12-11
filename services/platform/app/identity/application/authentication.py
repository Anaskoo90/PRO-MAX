"""
Authentication submodule: login, logout, refresh, JWT issuance, OAuth2/OIDC
login, session listing/revocation (device management), remember-me.

Every handler follows the same shape: open a UnitOfWork, load/mutate
aggregates, persist, pull + dispatch domain events, commit. Access tokens
are short-lived JWTs (platform_core.security.token); refresh tokens are
opaque random strings, looked up by HMAC hash (platform_core.security.hashing)
against identity.sessions.refresh_token_hash — never parsed client-side, so
there's no reason to pay JWT's structure/overhead for them.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import jwt

from app.identity.application import audit_events
from app.identity.application.dtos import AuthTokens, LoginResult, SessionDTO
from app.identity.application.organization_status import assert_organization_active
from app.identity.application.ports import IdentityUnitOfWorkPort, OAuth2ClientPort
from app.identity.application.security import LoginThrottle, SecurityService
from app.identity.domain.audit import AuditEventCategory, AuditLogRecord
from app.identity.domain.entities import Session, User, UserStatus
from app.identity.domain.events import (
    RefreshTokenReuseDetected,
    SessionRevoked,
    SuspiciousLoginDetected,
    UserLoggedIn,
    UserLoggedOut,
)
from app.identity.domain.exceptions import (
    InvalidCredentialsError,
    InvalidTokenError,
    OAuthProviderNotConfiguredError,
    OrganizationNotFoundError,
    SessionNotFoundError,
    UserNotFoundError,
)
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.events.integration_event import append_domain_events_to_outbox
from app.platform_core.logging.audit_logger import AuditLogger
from app.platform_core.logging.logger import get_logger
from app.platform_core.messaging.idempotency import IdempotencyStore
from app.platform_core.security.hashing import PasswordHashingService, hash_for_lookup
from app.platform_core.security.token import JwtTokenService
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow

_logger = get_logger("identity.authentication")

@dataclass(frozen=True, slots=True, kw_only=True)
class AuthPolicy:
    # Required, no default (PR 1, finding S1): the pepper keys every refresh, reset and MFA
    # challenge hash, so a built-in fallback would be a publicly known production secret.
    refresh_token_pepper: str = field(repr=False)
    lockout_threshold: int = 5
    lockout_duration: timedelta = timedelta(minutes=15)
    access_token_ttl: timedelta = timedelta(minutes=15)
    mfa_challenge_ttl: timedelta = timedelta(minutes=5)
    # Absolute lifetime of a login (token family), however often it is refreshed.
    # Each rotation slides the expiry forward (30 days / 12 hours); without a cap a
    # stolen refresh token that keeps being rotated would never expire.
    max_session_lifetime_remember_me: timedelta = timedelta(days=90)
    max_session_lifetime: timedelta = timedelta(days=7)


class AuthenticationService:
    def __init__(
        self,
        *,
        uow_factory,
        password_hasher: PasswordHashingService,
        token_service: JwtTokenService,
        dispatcher: EventDispatcher,
        audit_logger: AuditLogger,
        security_service: SecurityService | None = None,
        policy: AuthPolicy,
        login_throttle: LoginThrottle | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._password_hasher = password_hasher
        self._token_service = token_service
        self._dispatcher = dispatcher
        self._audit_logger = audit_logger
        self._security_service = security_service
        self._policy = policy
        self._login_throttle = login_throttle
        # Verified against when no account matches, so an unknown email costs the same
        # hashing time as a known one (no account discovery by timing).
        self._dummy_password_hash = password_hasher.hash(secrets.token_urlsafe(32))

    @staticmethod
    async def _assert_organization_active(uow, org_id: OrgId, *, lock: bool) -> None:
        """Members of a suspended/deactivated organization cannot authenticate
        (see organization_status.assert_organization_active for the rule and
        the locking discipline)."""
        await assert_organization_active(uow, org_id, lock=lock)

    async def login(
        self,
        *,
        org_id: OrgId | None = None,
        org_slug: str | None = None,
        email: str,
        password: str,
        ip_address: str,
        device_info: dict | None,
        remember_me: bool,
    ) -> LoginResult:
        """Callers identify the organization by UUID (internal/API clients,
        unchanged) or by slug (the web dashboard's login form, Phase 2B) —
        exactly one must be given (enforced by LoginRequest at the API
        boundary); everything below this point only ever deals with the
        resolved UUID, so the rest of this method's logic is untouched."""
        resolved_org_id = await self._resolve_org_id(org_id=org_id, org_slug=org_slug)

        if self._security_service is not None:
            await self._security_service.check_login_allowed(org_id=resolved_org_id, ip_address=ip_address)
        # Counted before the account is looked up or the password checked: same behaviour
        # for every email, and exact under concurrent attempts (see LoginThrottle). This
        # replaces the account-wide lock, which let anyone lock an owner out.
        source = ip_address or "unknown"
        if self._login_throttle is not None:
            await self._login_throttle.register_attempt(
                org_id=resolved_org_id, email=email, ip_address=source
            )

        async with self._uow_factory() as uow:
            user = await uow.users.get_by_email(resolved_org_id, email.strip().lower())
            if user is None:
                self._password_hasher.verify(password, self._dummy_password_hash)
                raise InvalidCredentialsError()

            if not self._password_hasher.verify(password, user.password_hash):
                # Nothing is written to the user row: failures are counted by LoginThrottle.
                # (A row update here made concurrent guesses collide with 409s that only
                # existing accounts produced.) The audit entry is an insert, bounded by the
                # throttle, and never contends.
                await audit_events.record(
                    uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                    action="login_failed", actor_user_id=None, resource_type="user",
                    resource_id=user.id, ip_address=ip_address,
                    metadata={"reason": "invalid_password"},
                )
                await uow.commit()
                raise InvalidCredentialsError()

            # The right password from this source: its counter starts over.
            if self._login_throttle is not None:
                await self._login_throttle.clear_after_success(
                    org_id=resolved_org_id, email=email, ip_address=source
                )

            await self._assert_organization_active(uow, user.org_id, lock=True)
            user.assert_can_authenticate()

            if user.mfa_enabled:
                challenge_token = self._token_service.issue_mfa_challenge_token(
                    user_id=user.id,
                    org_id=user.org_id,
                    credential_fingerprint=self._credential_fingerprint(user),
                    ttl=self._policy.mfa_challenge_ttl,
                )
                return LoginResult(
                    mfa_challenge_token=challenge_token,
                    mfa_available_factors=("totp", "recovery_code"),
                )

            user.record_successful_login()
            suspicious = await self._is_suspicious(user_id=user.id, ip_address=ip_address)
            tokens, session = await self._issue_session(
                uow, user, ip_address=ip_address, device_info=device_info, remember_me=remember_me
            )
            await uow.users.update(user)
            events = user.pull_domain_events()
            events.append(UserLoggedIn(aggregate_id=user.id, session_id=session.id))
            if suspicious:
                events.append(SuspiciousLoginDetected(aggregate_id=user.id, session_id=session.id, ip_address=ip_address))
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="login_succeeded", actor_user_id=user.id, resource_type="user",
                resource_id=user.id, ip_address=ip_address,
                metadata={"mfa": False, "suspicious": bool(suspicious)},
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            await self._audit_logger.record(
                org_id=resolved_org_id, actor_id=user.id, action="login", resource_type="user", resource_id=str(user.id)
            )
            return LoginResult(tokens=tokens)

    async def _resolve_org_id(self, *, org_id: OrgId | None, org_slug: str | None) -> OrgId:
        if org_id is not None:
            return org_id
        if org_slug is None:
            raise ValueError("Either org_id or org_slug must be provided")
        async with self._uow_factory() as uow:
            org = await uow.organizations.get_by_slug(org_slug)
            if org is None:
                raise OrganizationNotFoundError(org_slug)
            return OrgId(org.id)

    async def login_external(
        self,
        *,
        user_id: EntityId,
        ip_address: str,
        device_info: dict | None,
    ) -> LoginResult:
        """Complete login for an identity already verified by an external provider.

        Local MFA remains mandatory when enrolled; OAuth replaces the password
        factor, not the platform's second-factor policy.
        """
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            await self._assert_organization_active(uow, user.org_id, lock=True)
            user.assert_can_authenticate()
            if user.mfa_enabled:
                return LoginResult(
                    mfa_challenge_token=self._token_service.issue_mfa_challenge_token(
                        user_id=user.id,
                        org_id=user.org_id,
                        credential_fingerprint=self._credential_fingerprint(user),
                        ttl=self._policy.mfa_challenge_ttl,
                    ),
                    mfa_available_factors=("totp", "recovery_code"),
                )

        tokens = await self.complete_mfa_challenge(
            user_id=user_id,
            ip_address=ip_address,
            device_info=device_info,
            remember_me=False,
            credential_fingerprint=None,  # verified by the OAuth provider just now, no challenge
        )
        return LoginResult(tokens=tokens)

    async def complete_mfa_challenge(
        self,
        *,
        user_id: EntityId,
        ip_address: str,
        device_info: dict | None,
        remember_me: bool,
        credential_fingerprint: str | None,
    ) -> AuthTokens:
        """Called by mfa.py's VerifyMfaChallenge after a successful MFA
        check — kept here since session/token issuance is Authentication's
        responsibility, not MFA's.

        ``credential_fingerprint`` is the one the challenge was issued with (None only for the
        OAuth path, which issues no challenge). The user row is locked before it is compared:
        a password change committed since the challenge was issued refuses it, and one still in
        flight waits for this login and then revokes the session it creates."""
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            await self._assert_organization_active(uow, user.org_id, lock=True)
            # FOR NO KEY UPDATE, not FOR SHARE: this transaction updates the user row below, and
            # two concurrent completions each upgrading a shared lock would deadlock.
            user = await uow.users.get_by_id_for_update(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            if credential_fingerprint is not None and not hmac.compare_digest(
                credential_fingerprint, self._credential_fingerprint(user)
            ):
                raise InvalidCredentialsError()
            user.assert_can_authenticate()
            user.record_successful_login()
            suspicious = await self._is_suspicious(user_id=user.id, ip_address=ip_address)
            tokens, session = await self._issue_session(
                uow, user, ip_address=ip_address, device_info=device_info, remember_me=remember_me
            )
            events = [UserLoggedIn(aggregate_id=user.id, session_id=session.id)]
            if suspicious:
                events.append(SuspiciousLoginDetected(aggregate_id=user.id, session_id=session.id, ip_address=ip_address))
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="login_succeeded", actor_user_id=user.id, resource_type="user",
                resource_id=user.id, ip_address=ip_address,
                metadata={"mfa": True, "suspicious": bool(suspicious)},
            )
            await uow.users.update(user)
            await append_domain_events_to_outbox(
                uow.outbox,
                events,
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch_all(events)
            await self._audit_logger.record(
                org_id=user.org_id,
                actor_id=user.id,
                action="login",
                resource_type="user",
                resource_id=str(user.id),
            )
            return tokens

    def _credential_fingerprint(self, user: User) -> str:
        """Keyed digest of the user's current password hash: changes whenever the password
        does, reveals nothing about it, and is what an MFA challenge is bound to."""
        return hash_for_lookup(
            f"mfa-challenge-credential:{user.password_hash or ''}",
            secret_pepper=self._policy.refresh_token_pepper,
        )

    async def _is_suspicious(self, *, user_id: EntityId, ip_address: str) -> bool:
        if self._security_service is None:
            return False
        return await self._security_service.suspicious_login_detector.is_suspicious(
            user_id=user_id, ip_address=ip_address
        )

    async def _issue_session(
        self,
        uow: IdentityUnitOfWorkPort,
        user: User,
        *,
        ip_address: str,
        device_info: dict | None,
        remember_me: bool,
        family_id: EntityId | None = None,
        not_after: datetime | None = None,
    ) -> tuple[AuthTokens, Session]:
        # family_id=None starts a new token family (login / MFA); a rotation passes the parent's
        # and the family's absolute deadline (not_after).
        raw_refresh_token = secrets.token_urlsafe(48)
        refresh_token_hash = hash_for_lookup(raw_refresh_token, secret_pepper=self._policy.refresh_token_pepper)
        session = Session.create(
            user_id=user.id,
            refresh_token_hash=refresh_token_hash,
            device_info=device_info,
            ip_address=ip_address,
            remember_me=remember_me,
            family_id=family_id,
            not_after=not_after,
        )
        await uow.sessions.add(session)
        access_token = self._token_service.issue_access_token(
            user_id=user.id, org_id=user.org_id, scopes=[], session_id=session.id,
            ttl=self._policy.access_token_ttl,
        )
        tokens = AuthTokens(
            access_token=access_token,
            refresh_token=raw_refresh_token,
            expires_in_seconds=int(self._policy.access_token_ttl.total_seconds()),
            refresh_token_expires_at=session.expires_at,
        )
        return tokens, session

    async def refresh(self, *, raw_refresh_token: str, ip_address: str | None = None) -> AuthTokens:
        """Exchange a refresh token for a new one (rotation).

        A refresh token is single-use. The atomic claim below is the only place a token can be
        spent; presenting one that was already rotated is a replay and revokes its whole family.
        Every failure is the same generic SessionNotFoundError (no oracle, no identifiers).

        Strict policy, no grace window: a concurrent duplicate request, or a retry after the
        rotation response was lost, is indistinguishable from a replay and therefore also ends
        the family (the user has to sign in again). Clients coordinate their refreshes to make
        this rare; it cannot be excluded entirely.

        Concurrency protocol (review findings C1/C2). Locks, always in this order:
          1. organization row FOR SHARE  - serializes with suspension/deactivation;
          2. user row FOR SHARE          - serializes with password reset and every other
             change that updates the user row, so no successor can be created while such a
             change is in flight, and the change's revocation sees every session;
          3. token family (advisory)     - serializes rotation with replay handling and with
             any other rotation of the same family;
          4. session rows.
        The replay path takes only 3 then 4 (never 1 or 2 afterwards), so no cycle is possible.
        """
        refresh_token_hash = hash_for_lookup(raw_refresh_token, secret_pepper=self._policy.refresh_token_pepper)
        async with self._uow_factory() as uow:
            session = await uow.sessions.get_by_refresh_token_hash(refresh_token_hash)
            if session is None:
                raise SessionNotFoundError()
            if session.rotated_at is not None:
                await self._handle_refresh_token_reuse(uow, session, ip_address)
                raise SessionNotFoundError()
            if not session.is_active():
                raise SessionNotFoundError()
            user = await uow.users.get_by_id(session.user_id)
            if user is None:
                raise SessionNotFoundError()
            # A suspended/deactivated account must not be able to mint new
            # tokens from a refresh token that predates the status change.
            await self._assert_organization_active(uow, user.org_id, lock=True)
            # Re-read the user under a shared lock: a concurrent password reset (or any other
            # change to the user row) either commits first - and has then already revoked
            # this session, so the claim below matches nothing - or waits until this rotation
            # has committed, and then revokes its successor too.
            user = await uow.users.get_by_id_for_share(session.user_id)
            if user is None:
                raise SessionNotFoundError()
            user.assert_can_authenticate()
            await uow.sessions.lock_family(session.family_id)

            family_deadline = await self._family_deadline(uow, session)
            if family_deadline <= utcnow():
                # The login reached its absolute lifetime: end it (committed, since the raise
                # below rolls the unit of work back) and require a fresh sign-in.
                await uow.sessions.revoke_family(session.family_id)
                await uow.commit()
                raise SessionNotFoundError()

            # The atomic claim. If it matches nothing, another request spent (or something revoked)
            # this token after our read above; re-read the committed state to tell which.
            claimed = await uow.sessions.claim_for_rotation(refresh_token_hash)
            if claimed is None:
                latest = await uow.sessions.get_by_refresh_token_hash(refresh_token_hash)
                if latest is not None and latest.rotated_at is not None:
                    await self._handle_refresh_token_reuse(uow, latest, ip_address)
                raise SessionNotFoundError()

            tokens, _ = await self._issue_session(
                uow,
                user,
                ip_address=claimed.ip_address,
                device_info=claimed.device_info,
                remember_me=claimed.remember_me,
                family_id=claimed.family_id,
                not_after=family_deadline,
            )
            await uow.commit()
            return tokens

    async def _family_deadline(self, uow: IdentityUnitOfWorkPort, session: Session) -> datetime:
        """When this login must end regardless of refreshes: the family root's creation time
        plus the absolute lifetime. If the root row is gone, never extend past this session."""
        root = (
            session
            if session.id == session.family_id
            else await uow.sessions.get_by_id(session.family_id)
        )
        if root is None:
            return session.expires_at
        lifetime = (
            self._policy.max_session_lifetime_remember_me
            if session.remember_me
            else self._policy.max_session_lifetime
        )
        return root.created_at + lifetime

    async def _handle_refresh_token_reuse(
        self, uow: IdentityUnitOfWorkPort, session: Session, ip_address: str | None
    ) -> None:
        """Revoke the replayed token's family and leave a durable trace.

        Commits itself: the caller raises right after, and an exception inside the unit of work
        would otherwise roll the revocation back. Nothing is written when the family had no live
        session left, so repeated replays cannot flood the audit log.
        """
        # Under the family lock, the revocation runs after any in-flight rotation of this family
        # has committed (or before it starts), so it sees - and ends - whatever that rotation
        # produced. Without it, a rotation racing the replay could insert a successor the
        # revocation's snapshot never contained (review finding C1).
        await uow.sessions.lock_family(session.family_id)
        revoked = await uow.sessions.revoke_family(session.family_id)
        if not revoked:
            _logger.warning(
                "refresh_token_replay_on_inactive_family",
                user_id=str(session.user_id),
                family_id=str(session.family_id),
            )
            return
        user = await uow.users.get_by_id(session.user_id)
        if user is not None:
            event = RefreshTokenReuseDetected(
                aggregate_id=session.user_id,
                session_id=session.id,
                family_id=session.family_id,
                revoked_sessions=revoked,
            )
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=OrgId(user.org_id),
                    category=AuditEventCategory.AUTHENTICATION,
                    action="refresh_token_reuse_detected",
                    actor_user_id=UserId(session.user_id),
                    resource_type="session_family",
                    resource_id=str(session.family_id),
                    ip_address=ip_address,
                    metadata={"revoked_sessions": revoked},
                )
            )
            await append_domain_events_to_outbox(uow.outbox, [event], org_id=OrgId(user.org_id))
        _logger.warning(
            "refresh_token_reuse_detected",
            user_id=str(session.user_id),
            family_id=str(session.family_id),
            revoked_sessions=revoked,
        )
        await uow.commit()

    async def logout(self, *, raw_refresh_token: str) -> None:
        refresh_token_hash = hash_for_lookup(raw_refresh_token, secret_pepper=self._policy.refresh_token_pepper)
        async with self._uow_factory() as uow:
            session = await uow.sessions.get_by_refresh_token_hash(refresh_token_hash)
            if session is None:
                return  # logout is idempotent
            # Any token of the family ends the whole family, including a stale (already rotated)
            # one: the user's intent is to sign this login out, not just one historical row.
            # Under the family lock, like replay handling: a rotation in flight either commits
            # first (its successor is revoked here) or runs after and finds its token revoked.
            await uow.sessions.lock_family(session.family_id)
            await uow.sessions.revoke_family(session.family_id)
            user = await uow.users.get_by_id(session.user_id)
            if user is None:
                raise UserNotFoundError(session.user_id)
            event = UserLoggedOut(aggregate_id=session.user_id, session_id=session.id)
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="logout", actor_user_id=user.id, resource_type="session",
                resource_id=session.id,
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                [event],
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch(event)

    async def is_access_session_active(
        self,
        *,
        user_id: EntityId,
        session_id: EntityId,
    ) -> bool:
        """Validate an access token's persisted session binding.

        Access JWTs remain self-contained for their claims, but their ``sid``
        is checked against the session aggregate so logout, password reset,
        and explicit device revocation take effect immediately instead of
        waiting for the access-token TTL to elapse. The owning account AND its
        organization must also still be active, so a suspended/deactivated user
        or organization is rejected even if a session was somehow left
        unrevoked.
        """
        async with self._uow_factory() as uow:
            session = await uow.sessions.get_by_id(session_id)
            if (
                session is None
                or session.user_id != user_id
                or not session.is_active()
            ):
                return False
            user = await uow.users.get_by_id(user_id)
            if user is None or user.status != UserStatus.ACTIVE:
                return False
            org = await uow.organizations.get_by_id(user.org_id)
            return org is not None and org.is_active()

    async def list_sessions(self, *, user_id: EntityId, current_session_id: EntityId | None) -> list[SessionDTO]:
        async with self._uow_factory() as uow:
            sessions = await uow.sessions.list_active_for_user(user_id)
            return [
                SessionDTO(
                    id=s.id,
                    device_label=s.device_label(),
                    ip_address=s.ip_address,
                    created_at=s.created_at,
                    expires_at=s.expires_at,
                    is_current=(s.id == current_session_id),
                )
                for s in sessions
            ]

    async def revoke_session(self, *, user_id: EntityId, session_id: EntityId) -> None:
        async with self._uow_factory() as uow:
            session = await uow.sessions.get_by_id(session_id)
            if session is None or session.user_id != user_id:
                raise SessionNotFoundError(session_id)
            await uow.sessions.lock_family(session.family_id)  # see logout()
            await uow.sessions.revoke_family(session.family_id)
            user = await uow.users.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError(user_id)
            event = SessionRevoked(aggregate_id=user_id, session_id=session_id)
            await audit_events.record(
                uow, org_id=user.org_id, category=AuditEventCategory.AUTHENTICATION,
                action="session_revoked", actor_user_id=user_id, resource_type="session",
                resource_id=session_id,
            )
            await append_domain_events_to_outbox(
                uow.outbox,
                [event],
                org_id=user.org_id,
            )
            await uow.commit()
            await self._dispatcher.dispatch(event)


def _binding_hash(binding: str) -> str:
    return hashlib.sha256(binding.encode("utf-8")).hexdigest()


class OAuth2LoginService:
    """Find-or-create a local user from a verified external identity, then
    delegate to AuthenticationService for session/token issuance — external
    login is a user-provisioning concern layered on top of, not a
    replacement for, the core session model."""

    def __init__(
        self,
        *,
        uow_factory,
        oauth2_clients: dict[str, OAuth2ClientPort],
        authentication_service: AuthenticationService,
        token_service: JwtTokenService,
        state_replay_store: IdempotencyStore,
    ) -> None:
        self._uow_factory = uow_factory
        self._oauth2_clients = oauth2_clients
        self._authentication_service = authentication_service
        self._token_service = token_service
        self._state_replay_store = state_replay_store

    def build_authorization_url(
        self, *, provider_key: str, org_id: OrgId
    ) -> tuple[str, str, str]:
        """Start a flow: (authorization URL, state, binding nonce).

        The state is bound to the client that started the flow (review finding M3): it
        carries only a hash of a fresh random nonce, and the callback must present the nonce
        itself. The caller keeps the nonce where only that client has it - an HttpOnly cookie
        for a browser, the response body for an API client. A state alone (in a URL, a log, a
        link an attacker sends) therefore cannot finish a login in another browser.
        """
        client = self._client_for(provider_key)
        binding = secrets.token_urlsafe(32)
        state = self._token_service.issue_oauth_state_token(
            org_id=org_id,
            provider_key=provider_key,
            binding_hash=_binding_hash(binding),
        )
        code_challenge = None
        if client.uses_pkce:
            state_id = self._token_service.verify_oauth_state_token(state).state_id
            code_challenge = self._token_service.pkce_s256_challenge(
                self._token_service.derive_pkce_verifier(state_id)
            )
        url = client.build_authorization_url(state=state, code_challenge=code_challenge)
        return url, state, binding

    async def login_with_callback(
        self,
        *,
        provider_key: str,
        code: str,
        state: str,
        binding: str | None,
        ip_address: str,
        device_info: dict | None,
    ) -> LoginResult:
        client = self._client_for(provider_key)
        try:
            state_claims = self._token_service.verify_oauth_state_token(state)
        except (jwt.InvalidTokenError, KeyError, TypeError, ValueError) as exc:
            raise InvalidTokenError("oauth_state") from exc
        if state_claims.provider_key != provider_key:
            raise InvalidTokenError("oauth_state")
        # Checked before the state is marked used, so a caller without the nonce cannot burn
        # the rightful client's state; constant-time so the hash cannot be probed.
        if not binding or not hmac.compare_digest(
            _binding_hash(binding), state_claims.binding_hash
        ):
            raise InvalidTokenError("oauth_state")
        replay_ttl = max(1, state_claims.expires_at_epoch - int(utcnow().timestamp()))
        is_first_use = await self._state_replay_store.check_and_mark(
            f"oauth_state:{state_claims.state_id}",
            ttl_seconds=replay_ttl,
        )
        if not is_first_use:
            raise InvalidTokenError("oauth_state")

        code_verifier = (
            self._token_service.derive_pkce_verifier(state_claims.state_id)
            if client.uses_pkce
            else None
        )
        token_response = await client.exchange_code(code, code_verifier=code_verifier)
        identity = await client.fetch_external_identity(token_response)
        if not identity.email or not identity.email_verified:
            raise InvalidCredentialsError()
        normalized_email = identity.email.strip().lower()

        async with self._uow_factory() as uow:
            user = await uow.users.get_by_email(state_claims.org_id, normalized_email)
            if user is None:
                # Organization membership is provisioned only through the
                # existing registration/invitation flows. OAuth must never be
                # an invitation bypass merely because an org UUID is known.
                raise InvalidCredentialsError()

        return await self._authentication_service.login_external(
            user_id=user.id,
            ip_address=ip_address,
            device_info=device_info,
        )

    def _client_for(self, provider_key: str) -> OAuth2ClientPort:
        try:
            return self._oauth2_clients[provider_key]
        except KeyError as exc:
            raise OAuthProviderNotConfiguredError(provider_key) from exc
