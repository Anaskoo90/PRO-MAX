# ruff: noqa: E501  -- long SQL string literals read better unwrapped
"""P0-2: session families, rotation and reuse detection at the service level (fakes).

The behaviours that need real row locks and real transactions (atomic claim,
concurrent duplicates, constraints) are covered against PostgreSQL in
tests/identity/integration/test_refresh_rotation_http.py; this file pins the
domain rules and the orchestration.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from app.identity.domain.entities import Session
from app.identity.domain.exceptions import SessionNotFoundError
from app.platform_core.shared_kernel.types import EntityId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow

from tests.identity.unit.fakes import FakeUnitOfWork
from tests.identity.unit.test_authentication_service import (
    _PASSWORD,
    _make_org_and_active_user,
    _make_service,
)

pytestmark = pytest.mark.asyncio


class RecordingUnitOfWork(FakeUnitOfWork):
    """Counts commits so a test can prove an error path committed before raising."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.commits = 0
        self.events_at_commit: list[int] = []

    async def commit(self) -> None:
        self.commits += 1
        self.events_at_commit.append(len(self.outbox.events))


async def _login(uow, service, org, *, email: str = "user@example.com"):
    result = await service.login(
        org_id=org.id,
        email=email,
        password=_PASSWORD,
        ip_address="127.0.0.1",
        device_info=None,
        remember_me=False,
    )
    return result.tokens


def _sessions(uow):
    return sorted(uow.sessions.sessions.values(), key=lambda s: s.created_at)


def _reuse_audit_records(uow):
    return [r for r in uow.audit_logs.records if r.action == "refresh_token_reuse_detected"]


# --- domain ------------------------------------------------------------------


def _session(**over) -> Session:
    return Session.create(
        user_id=EntityId(new_uuid7()),
        refresh_token_hash="h",
        device_info=None,
        ip_address="1.2.3.4",
        remember_me=False,
        **over,
    )


def test_a_new_session_starts_its_own_family() -> None:
    session = _session()

    assert session.family_id == session.id
    assert session.rotated_at is None


def test_a_successor_inherits_the_family_it_is_given() -> None:
    family = EntityId(new_uuid7())

    assert _session(family_id=family).family_id == family


def test_rotating_a_session_revokes_it_and_records_why() -> None:
    session = _session()

    session.rotate()

    assert session.rotated_at is not None and session.revoked_at is not None
    assert session.rotated_at == session.revoked_at
    assert not session.is_active()


def test_revoking_without_rotating_leaves_rotated_at_empty() -> None:
    session = _session()

    session.revoke()

    assert session.revoked_at is not None and session.rotated_at is None


# --- login / rotation ----------------------------------------------------------


async def test_each_login_creates_a_new_family() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)

    await _login(uow, service, org)
    await _login(uow, service, org)

    a, b = _sessions(uow)
    assert a.family_id == a.id and b.family_id == b.id and a.family_id != b.family_id


async def test_rotation_keeps_the_family_and_leaves_exactly_one_active_session() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)

    rotated = await service.refresh(raw_refresh_token=tokens.refresh_token)

    first, second = _sessions(uow)
    assert second.family_id == first.family_id == first.id
    assert first.rotated_at is not None and not first.is_active()
    assert second.is_active() and second.rotated_at is None
    assert rotated.refresh_token != tokens.refresh_token


# --- reuse detection -----------------------------------------------------------


async def test_reusing_a_rotated_token_revokes_the_family_audits_it_and_commits_before_raising() -> (
    None
):
    uow = RecordingUnitOfWork()
    org, user = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    await service.refresh(raw_refresh_token=tokens.refresh_token)
    commits_before = uow.commits

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token=tokens.refresh_token)

    assert all(not s.is_active() for s in _sessions(uow))
    assert uow.commits == commits_before + 1  # the revocation survives the exception
    assert len(_reuse_audit_records(uow)) == 1
    assert _reuse_audit_records(uow)[0].actor_user_id == user.id
    assert any(
        e.payload["event_type"] == "identity.refresh_token_reuse_detected"
        for e in uow.outbox.events
    )


async def test_repeated_replays_are_audited_once() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    await service.refresh(raw_refresh_token=tokens.refresh_token)

    for _ in range(3):
        with pytest.raises(SessionNotFoundError):
            await service.refresh(raw_refresh_token=tokens.refresh_token)

    assert len(_reuse_audit_records(uow)) == 1


async def test_a_token_revoked_for_another_reason_is_refused_without_family_action() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    mine = await _login(uow, service, org)
    other = await _login(uow, service, org)
    _sessions(uow)[0].revoke()  # `mine` was logged in first

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token=mine.refresh_token)

    assert _reuse_audit_records(uow) == []
    assert (await service.refresh(raw_refresh_token=other.refresh_token)).refresh_token


async def test_an_expired_token_is_refused_without_family_action() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    only = _sessions(uow)[0]
    only.expires_at = utcnow().replace(year=2000)

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token=tokens.refresh_token)

    assert _reuse_audit_records(uow) == []


async def test_an_unknown_token_is_refused_without_any_side_effect() -> None:
    uow = RecordingUnitOfWork()
    await _make_org_and_active_user(uow)
    service = _make_service(uow)

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token="never-issued")

    assert _reuse_audit_records(uow) == [] and uow.commits == 0


# --- logout ----------------------------------------------------------------------


async def test_logout_with_a_rotated_token_revokes_the_whole_family() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    await service.refresh(raw_refresh_token=tokens.refresh_token)

    await service.logout(raw_refresh_token=tokens.refresh_token)

    assert all(not s.is_active() for s in _sessions(uow))


async def test_a_replay_for_a_vanished_user_still_revokes_the_family_but_has_nothing_to_audit() -> (
    None
):
    """The only path that revokes a family without an audit record / outbox event, on purpose: audit rows
    and events belong to an organization, which is derived from the user. If the user no longer exists
    there is no organization to attach them to, but the stolen token must still die (and it is logged)."""
    uow = RecordingUnitOfWork()
    org, user = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    await service.refresh(raw_refresh_token=tokens.refresh_token)
    del uow.users.users[user.id]
    commits_before = uow.commits

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token=tokens.refresh_token)

    assert all(not s.is_active() for s in _sessions(uow))
    assert uow.commits == commits_before + 1
    assert _reuse_audit_records(uow) == []


# --- absolute session lifetime -------------------------------------------------


def test_not_after_caps_the_expiry_of_a_new_session() -> None:
    deadline = utcnow() + timedelta(hours=1)
    assert _session(not_after=deadline).expires_at == deadline
    far = utcnow() + timedelta(days=365)
    assert _session(not_after=far).expires_at < far  # the normal TTL still applies


async def test_rotation_never_extends_a_login_past_its_absolute_lifetime() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    root = _sessions(uow)[0]
    # The login started 6 days and 23 hours ago: one hour of its 7-day lifetime is left.
    root.created_at = utcnow() - timedelta(days=6, hours=23)

    await service.refresh(raw_refresh_token=tokens.refresh_token)

    successor = next(s for s in _sessions(uow) if s.is_active())
    assert successor.family_id == root.id
    assert successor.expires_at <= root.created_at + timedelta(days=7)


async def test_refresh_after_the_absolute_lifetime_is_refused_and_ends_the_login() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    rotated = await service.refresh(raw_refresh_token=tokens.refresh_token)
    _sessions(uow)[0].created_at = utcnow() - timedelta(days=8)  # the family root
    commits_before = uow.commits

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token=rotated.refresh_token)

    assert all(not s.is_active() for s in _sessions(uow))
    assert uow.commits == commits_before + 1  # the revocation is committed before the raise
    assert _reuse_audit_records(uow) == []  # not a replay


async def test_rotation_and_replay_handling_both_take_the_family_lock() -> None:
    uow = RecordingUnitOfWork()
    org, _ = await _make_org_and_active_user(uow)
    service = _make_service(uow)
    tokens = await _login(uow, service, org)
    family = _sessions(uow)[0].family_id

    await service.refresh(raw_refresh_token=tokens.refresh_token)
    assert uow.sessions.locked_families == [family]

    with pytest.raises(SessionNotFoundError):
        await service.refresh(raw_refresh_token=tokens.refresh_token)  # replay
    assert uow.sessions.locked_families == [family, family]
