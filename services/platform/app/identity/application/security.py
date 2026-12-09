"""
Security submodule: brute force protection, IP restrictions, device trust,
suspicious login detection, and the read-side of Audit Logs.

Account Lockout and Session Revocation are *not* reimplemented here — they
already exist on User (Authentication submodule, User.record_failed_login/
is_locked) and AuthenticationService.revoke_session respectively. This
module only adds what Authentication didn't already cover.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from app.identity.domain.audit import AuditEventCategory, AuditLogRecord
from app.identity.domain.events import SuspiciousLoginDetected
from app.identity.domain.exceptions import (
    BruteForceProtectionTriggeredError,
    IpAddressRestrictedError,
    SignInThrottledError,
)
from app.identity.domain.security_entities import TrustedDevice
from app.platform_core.logging.logger import get_logger
from app.platform_core.notifications.dispatcher import (
    NoProviderRegisteredError,
    NotificationChannel,
    NotificationDispatcher,
    NotificationRequest,
)
from app.platform_core.notifications.email_provider import EmailSendError
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import utcnow

_logger = get_logger("identity.security")


class RateLimitStore(Protocol):
    """Backing store for the brute-force sliding window. Production needs a
    shared store across replicas (Redis, via the same client the Messaging
    Foundation's idempotency store already uses) — InMemoryRateLimitStore
    below is single-process only, correct for local dev/tests, not for a
    multi-replica deployment."""

    async def increment_and_get(self, key: str, *, window_seconds: int) -> int: ...

    async def reset(self, key: str) -> None: ...


class InMemoryRateLimitStore:
    def __init__(self) -> None:
        self._hits: dict[str, list[datetime]] = {}

    async def increment_and_get(self, key: str, *, window_seconds: int) -> int:
        now = utcnow()
        cutoff = now - timedelta(seconds=window_seconds)
        hits = [t for t in self._hits.get(key, []) if t > cutoff]
        hits.append(now)
        self._hits[key] = hits
        return len(hits)

    async def reset(self, key: str) -> None:
        self._hits.pop(key, None)


class RedisRateLimitStore:
    """Shared fixed-window counter for multi-replica deployments.

    The Lua script makes increment-and-first-expiry atomic, avoiding a
    permanent key if a process dies between separate INCR and EXPIRE calls.
    """

    _INCREMENT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""

    def __init__(self, redis_client) -> None:
        self._redis = redis_client

    async def increment_and_get(self, key: str, *, window_seconds: int) -> int:
        result = await self._redis.eval(
            self._INCREMENT_SCRIPT,
            1,
            f"rate_limit:{key}",
            window_seconds,
        )
        return int(result)

    async def reset(self, key: str) -> None:
        await self._redis.delete(f"rate_limit:{key}")


@dataclass(frozen=True, slots=True)
class BruteForcePolicy:
    max_attempts_per_window: int = 20
    window_seconds: int = 300


class BruteForceGuard:
    def __init__(
        self, *, store: RateLimitStore, policy: BruteForcePolicy = BruteForcePolicy()
    ) -> None:
        self._store = store
        self._policy = policy

    async def check(self, *, ip_address: str, scope: str = "login") -> None:
        count = await self._store.increment_and_get(
            f"{scope}_attempts:{ip_address}", window_seconds=self._policy.window_seconds
        )
        if count > self._policy.max_attempts_per_window:
            raise BruteForceProtectionTriggeredError(
                retry_after_seconds=self._policy.window_seconds
            )


_RECOVERY_PER_TARGET = BruteForcePolicy(max_attempts_per_window=5, window_seconds=3600)
_RECOVERY_PER_IP = BruteForcePolicy(max_attempts_per_window=30, window_seconds=3600)


_LOGIN_PER_ACCOUNT_AND_IP = BruteForcePolicy(max_attempts_per_window=5, window_seconds=900)
_LOGIN_PER_ACCOUNT = BruteForcePolicy(max_attempts_per_window=50, window_seconds=3600)


class LoginThrottle:
    """Sign-in limits per account, replacing the account-wide lock.

    The old lock (5 wrong passwords from anywhere -> the account refused for 15 minutes,
    checked before the password) let anyone who knew an organization and email lock its
    owner out, and told them the account existed. Here every attempt is counted, atomically,
    *before* the password is checked, under two keys:

    - account + client IP: 5 attempts per 15 minutes. One source cannot keep guessing, and
      other sources (the real owner) are unaffected.
    - account, all sources: 50 attempts per hour, against distributed guessing.

    The account key is a hash of (organization, email) as typed, computed whether or not
    such an account exists, so refusals look the same for every email. A successful sign-in
    clears that source's counter. Counting before the check (not after a failure) keeps the
    limits exact under concurrent requests."""

    def __init__(
        self,
        *,
        store: RateLimitStore,
        per_account_and_ip: BruteForcePolicy = _LOGIN_PER_ACCOUNT_AND_IP,
        per_account: BruteForcePolicy = _LOGIN_PER_ACCOUNT,
    ) -> None:
        self._store = store
        self._per_account_and_ip = per_account_and_ip
        self._per_account = per_account

    @staticmethod
    def _account(org_id: object, email: str) -> str:
        return hashlib.sha256(f"{org_id}|{email.strip().lower()}".encode()).hexdigest()

    def _keys(self, org_id: object, email: str, ip_address: str) -> tuple[str, str]:
        account = self._account(org_id, email)
        return f"login_account_ip:{account}:{ip_address}", f"login_account:{account}"

    async def register_attempt(self, *, org_id: object, email: str, ip_address: str) -> None:
        source_key, account_key = self._keys(org_id, email, ip_address)
        from_source = await self._store.increment_and_get(
            source_key, window_seconds=self._per_account_and_ip.window_seconds
        )
        overall = await self._store.increment_and_get(
            account_key, window_seconds=self._per_account.window_seconds
        )
        if from_source > self._per_account_and_ip.max_attempts_per_window:
            raise SignInThrottledError(retry_after_seconds=self._per_account_and_ip.window_seconds)
        if overall > self._per_account.max_attempts_per_window:
            raise SignInThrottledError(retry_after_seconds=self._per_account.window_seconds)

    async def clear_after_success(self, *, org_id: object, email: str, ip_address: str) -> None:
        source_key, _ = self._keys(org_id, email, ip_address)
        await self._store.reset(source_key)


_REGISTRATION_PER_IP = BruteForcePolicy(max_attempts_per_window=5, window_seconds=3600)
_REGISTRATION_PER_EMAIL = BruteForcePolicy(max_attempts_per_window=3, window_seconds=86400)


class RegistrationLimiter:
    """Limits for the public organization registration: per client IP and per owner email
    (a hash of it, never the address itself). Every attempt counts, before any check or
    database work, so the refusal says nothing about which slugs or emails exist."""

    def __init__(
        self,
        *,
        store: RateLimitStore,
        per_ip: BruteForcePolicy = _REGISTRATION_PER_IP,
        per_email: BruteForcePolicy = _REGISTRATION_PER_EMAIL,
    ) -> None:
        self._per_ip = BruteForceGuard(store=store, policy=per_ip)
        self._per_email = BruteForceGuard(store=store, policy=per_email)

    async def check(self, *, owner_email: str, ip_address: str) -> None:
        email_key = hashlib.sha256(owner_email.strip().lower().encode()).hexdigest()
        await self._per_ip.check(ip_address=ip_address, scope="register_ip")
        await self._per_email.check(ip_address=email_key, scope="register_email")


class RecoveryRequestLimiter:
    """Limits for the public account-recovery endpoints (resend verification, forgot
    password). Two independent limits: per client IP, and per target account (organization
    + email) so one mailbox cannot be flooded from many IPs. The target key is a hash, so no
    email address is stored in Redis keys. Exceeding either raises the same error whether
    or not the account exists, so the limit reveals nothing about which accounts exist."""

    def __init__(
        self,
        *,
        store: RateLimitStore,
        per_target: BruteForcePolicy = _RECOVERY_PER_TARGET,
        per_ip: BruteForcePolicy = _RECOVERY_PER_IP,
    ) -> None:
        self._per_target = BruteForceGuard(store=store, policy=per_target)
        self._per_ip = BruteForceGuard(store=store, policy=per_ip)

    async def check(self, *, scope: str, org_key: str, email: str, ip_address: str) -> None:
        normalized = f"{org_key.strip().lower()}|{email.strip().lower()}"
        target = hashlib.sha256(normalized.encode()).hexdigest()
        await self._per_ip.check(ip_address=ip_address, scope=f"{scope}_ip")
        await self._per_target.check(ip_address=target, scope=f"{scope}_target")


class IpRestrictionChecker:
    def check(self, *, ip_address: str, allowlist: list[str], denylist: list[str]) -> None:
        try:
            addr = ipaddress.ip_address(ip_address)
        except ValueError:
            return  # not a parseable IP (e.g. test/dev placeholder) — nothing to restrict against

        for cidr in denylist:
            if addr in ipaddress.ip_network(cidr, strict=False):
                raise IpAddressRestrictedError(ip_address)

        if allowlist:
            if not any(addr in ipaddress.ip_network(cidr, strict=False) for cidr in allowlist):
                raise IpAddressRestrictedError(ip_address)


def fingerprint_device(*, user_agent: str, accept_language: str) -> str:
    raw = f"{user_agent}|{accept_language}"
    return hashlib.sha256(raw.encode()).hexdigest()


class DeviceTrustService:
    def __init__(self, *, uow_factory) -> None:
        self._uow_factory = uow_factory

    async def is_trusted(self, *, user_id: UserId, fingerprint_hash: str) -> bool:
        async with self._uow_factory() as uow:
            device = await uow.trusted_devices.get_by_fingerprint_hash(user_id, fingerprint_hash)
            return device is not None and device.is_valid()

    async def trust_device(self, *, user_id: UserId, fingerprint_hash: str, label: str) -> None:
        async with self._uow_factory() as uow:
            existing = await uow.trusted_devices.get_by_fingerprint_hash(user_id, fingerprint_hash)
            if existing is not None:
                return
            await uow.trusted_devices.add(
                TrustedDevice.create(
                    user_id=user_id, device_fingerprint_hash=fingerprint_hash, label=label
                )
            )
            await uow.commit()

    async def list_trusted_devices(self, *, user_id: UserId) -> list[TrustedDevice]:
        async with self._uow_factory() as uow:
            return await uow.trusted_devices.list_for_user(user_id)

    async def revoke_device(self, *, user_id: UserId, device_id: EntityId) -> None:
        async with self._uow_factory() as uow:
            await uow.trusted_devices.delete_for_user(device_id, user_id)
            await uow.commit()


class SuspiciousLoginDetector:
    """A new-IP heuristic: if the login IP hasn't appeared in the user's
    recent active sessions, the login is flagged. Deliberately simple —
    geolocation/ASN-based scoring is a real enhancement but needs a data
    source never selected anywhere in this platform's design."""

    def __init__(self, *, uow_factory) -> None:
        self._uow_factory = uow_factory

    async def is_suspicious(self, *, user_id: UserId, ip_address: str) -> bool:
        async with self._uow_factory() as uow:
            sessions = await uow.sessions.list_active_for_user(user_id)
            known_ips = {s.ip_address for s in sessions}
            return bool(known_ips) and ip_address not in known_ips


@dataclass(frozen=True, slots=True)
class AuditLogEntryDTO:
    id: UUID
    org_id: UUID
    source: str
    category: str
    action: str
    actor_user_id: UUID | None
    resource_type: str
    resource_id: str
    ip_address: str | None
    metadata: dict[str, Any]
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class _AuditLogSource:
    uow_factory: Any
    category_type: type[StrEnum]


class AuditLogQueryService:
    """Federated read model over each context's append-only audit table.

    Writes stay inside their owning bounded context and schema. Composition
    roots register their read source here, preserving schema ownership while
    giving the organization audit endpoint one complete chronological view.
    """

    def __init__(self, *, uow_factory) -> None:
        self._sources: dict[str, _AuditLogSource] = {}
        self.register_source(
            source="identity",
            uow_factory=uow_factory,
            category_type=AuditEventCategory,
        )

    def register_source(
        self,
        *,
        source: str,
        uow_factory,
        category_type: type[StrEnum],
    ) -> None:
        if source in self._sources:
            raise ValueError(f"Audit log source '{source}' is already registered")
        self._sources[source] = _AuditLogSource(
            uow_factory=uow_factory,
            category_type=category_type,
        )

    async def list_for_org(
        self,
        *,
        org_id: OrgId,
        category: str | None = None,
        source: str | None = None,
        limit: int = 50,
    ) -> list[AuditLogEntryDTO]:
        selected_sources = [
            (source_name, audit_source)
            for source_name, audit_source in self._sources.items()
            if source is None or source_name == source
        ]
        pages = await asyncio.gather(
            *(
                self._load_source(
                    source_name=source_name,
                    audit_source=audit_source,
                    org_id=org_id,
                    category=category,
                    limit=limit,
                )
                for source_name, audit_source in selected_sources
            )
        )
        records = [record for page in pages for record in page]
        records.sort(key=lambda record: record.occurred_at, reverse=True)
        return records[:limit]

    @staticmethod
    async def _load_source(
        *,
        source_name: str,
        audit_source: _AuditLogSource,
        org_id: OrgId,
        category: str | None,
        limit: int,
    ) -> list[AuditLogEntryDTO]:
        category_filter: StrEnum | None = None
        if category is not None:
            try:
                category_filter = audit_source.category_type(category)
            except ValueError:
                return []

        async with audit_source.uow_factory() as uow:
            source_records = await uow.audit_logs.list_for_org(
                org_id,
                category=category_filter,
                limit=limit,
            )
        return [
            AuditLogEntryDTO(
                id=record.id,
                org_id=record.org_id,
                source=source_name,
                category=record.category.value,
                action=record.action,
                actor_user_id=record.actor_user_id,
                resource_type=record.resource_type,
                resource_id=record.resource_id,
                ip_address=getattr(record, "ip_address", None),
                metadata=record.metadata,
                occurred_at=record.occurred_at,
            )
            for record in source_records
        ]


class SecurityService:
    """Facade AuthenticationService calls into during login — kept as one
    injected collaborator rather than four, so login()'s signature doesn't
    grow a parameter per security concern."""

    def __init__(
        self,
        *,
        brute_force_guard: BruteForceGuard,
        ip_restriction_checker: IpRestrictionChecker,
        device_trust_service: DeviceTrustService,
        suspicious_login_detector: SuspiciousLoginDetector,
        uow_factory,
    ) -> None:
        self.brute_force_guard = brute_force_guard
        self.ip_restriction_checker = ip_restriction_checker
        self.device_trust_service = device_trust_service
        self.suspicious_login_detector = suspicious_login_detector
        self._uow_factory = uow_factory

    async def check_login_allowed(self, *, org_id: OrgId, ip_address: str) -> None:
        await self.brute_force_guard.check(ip_address=ip_address)
        async with self._uow_factory() as uow:
            org = await uow.organizations.get_by_id(org_id)
        if org is not None:
            self.ip_restriction_checker.check(
                ip_address=ip_address, allowlist=org.ip_allowlist(), denylist=org.ip_denylist()
            )

    async def record_authentication_audit(
        self, *, org_id: OrgId, actor_user_id: UUID, action: str, ip_address: str
    ) -> None:
        async with self._uow_factory() as uow:
            await uow.audit_logs.add(
                AuditLogRecord.create(
                    org_id=org_id,
                    category=AuditEventCategory.AUTHENTICATION,
                    action=action,
                    actor_user_id=UserId(actor_user_id),
                    resource_type="user",
                    resource_id=str(actor_user_id),
                    ip_address=ip_address,
                )
            )
            await uow.commit()


class SuspiciousLoginNotifier:
    """Subscribed to SuspiciousLoginDetected in composition.py, same
    event-dispatcher pattern used to decouple Email Verification from User
    Management — this module doesn't need to be called directly by
    AuthenticationService, only to react to what it publishes."""

    def __init__(self, *, uow_factory, notification_dispatcher: NotificationDispatcher) -> None:
        self._uow_factory = uow_factory
        self._notification_dispatcher = notification_dispatcher

    async def on_suspicious_login_detected(self, event: SuspiciousLoginDetected) -> None:
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(EntityId(event.aggregate_id))
        if user is None:
            return
        try:
            await self._notification_dispatcher.dispatch(
                NotificationRequest(
                    org_id=user.org_id,
                    channel=NotificationChannel.EMAIL,
                    recipient=str(user.email),
                    recipient_user_id=user.id,
                    subject="New sign-in to your GuildDesk account",
                    body=f"A new sign-in was detected from IP address {event.ip_address}. "
                    "If this wasn't you, reset your password immediately.",
                    in_app_body=f"A new sign-in was detected from IP address {event.ip_address}.",
                )
            )
        except NoProviderRegisteredError:
            # No email provider is wired in this environment yet (a real
            # SES/SendGrid/etc. integration is a deployment-time decision,
            # not made in platform_core — see EmailProvider's docstring).
            # The login itself already succeeded and its own event already
            # fired; failing to deliver this best-effort security alert must
            # not turn a valid login into a 500. Any other notification
            # failure (a misbehaving real provider, etc.) still propagates.
            await _logger.awarning(
                "suspicious_login_alert_skipped_no_provider",
                user_id=str(user.id),
                ip_address=event.ip_address,
            )
        except EmailSendError as exc:
            await _logger.awarning(
                "suspicious_login_alert_delivery_failed",
                user_id=str(user.id),
                ip_address=event.ip_address,
                error_type=type(exc).__name__,
            )
