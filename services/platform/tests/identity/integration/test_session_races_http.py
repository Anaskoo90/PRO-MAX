"""Races between refresh-token rotation and the operations that must end a login.

Real application, real PostgreSQL, independent transactions. Each test pauses one
operation at a precise point with an asyncio gate (monkeypatched around the real
code), runs the other operation concurrently, then releases the gate. The pause
points are the ones where the vulnerable implementation let a new session escape:

* a replay of a rotated token racing the attacker's own rotation (review C1):
  the family revocation ran on a snapshot that did not contain the session the
  rotation was inserting, so it survived and no incident was recorded;
* a password reset racing a rotation (review C2): the reset listed the user's
  live sessions, a rotation committed a successor the list did not contain, and
  that successor outlived the reset.

Every gated wait has a timeout, so a lock-ordering bug shows up as a failure,
not a hung suite.
"""

# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio
import secrets

import pytest
from app.identity.application.password_management import PasswordManagementService
from app.identity.domain.entities import PasswordResetToken
from app.identity.domain.exceptions import InvalidCredentialsError
from app.identity.infrastructure.repositories import SqlAlchemySessionRepository
from app.main import identity_module
from app.platform_core.security.hashing import hash_for_lookup
from sqlalchemy import text

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NEW_PASSWORD = "Another-Strong-Passphrase-42!"
GATE_TIMEOUT = 10


async def _refresh(env, token: str):
    return await env.client.post(f"{API}/auth/refresh", json={"refresh_token": token})


async def _live_sessions(env, user_id) -> int:
    async with env.make_uow() as uow:
        return (
            await uow.session.execute(
                text(
                    "SELECT count(*) FROM identity.sessions "
                    "WHERE user_id = :u AND revoked_at IS NULL"
                ),
                {"u": user_id},
            )
        ).scalar_one()


async def _reuse_audit_rows(env, user_id) -> int:
    async with env.make_uow() as uow:
        return (
            await uow.session.execute(
                text(
                    "SELECT count(*) FROM identity.audit_logs "
                    "WHERE action = 'refresh_token_reuse_detected' AND actor_user_id = :u"
                ),
                {"u": user_id},
            )
        ).scalar_one()


class Gate:
    """Pauses the first call of a wrapped coroutine after it ran, until released."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.release = asyncio.Event()

    def wrap(self, original):
        gate = self

        async def wrapper(*args, **kwargs):
            result = await original(*args, **kwargs)
            if not gate.reached.is_set():
                gate.reached.set()
                await asyncio.wait_for(gate.release.wait(), GATE_TIMEOUT)
            return result

        return wrapper


async def _issue_reset_token(user_id) -> str:
    service = identity_module.password_management_service
    raw = secrets.token_urlsafe(32)
    async with identity_module._uow_factory() as uow:
        await uow.password_reset_tokens.add(
            PasswordResetToken.create(
                user_id=user_id,
                token_hash=hash_for_lookup(raw, secret_pepper=service._token_pepper),
            )
        )
        await uow.commit()
    return raw


# --- C1: replay vs. rotation -----------------------------------------------------------------


async def test_replay_racing_the_attackers_rotation_still_ends_the_family_and_is_recorded(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("race-replay")
    stolen = (await http_env.login_ok(tenant))["refresh_token"]
    attacker_token = (await _refresh(http_env, stolen)).json()["data"]["refresh_token"]

    gate = Gate()  # the attacker's rotation pauses right after it claimed its token
    monkeypatch.setattr(
        SqlAlchemySessionRepository,
        "claim_for_rotation",
        gate.wrap(SqlAlchemySessionRepository.claim_for_rotation),
    )

    attacker = asyncio.create_task(_refresh(http_env, attacker_token))
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    victim_replay = asyncio.create_task(_refresh(http_env, stolen))
    await asyncio.sleep(0.5)  # the replay is now running against the open rotation
    gate.release.set()
    attacker_response, replay_response = await asyncio.wait_for(
        asyncio.gather(attacker, victim_replay), 30
    )

    assert replay_response.status_code == 404
    # Whatever the attacker's in-flight rotation produced, nothing of the family survives...
    assert await _live_sessions(http_env, tenant.user.id) == 0
    if attacker_response.status_code == 200:
        new_token = attacker_response.json()["data"]["refresh_token"]
        assert (await _refresh(http_env, new_token)).status_code == 404
    # ...and the incident is recorded exactly once.
    assert await _reuse_audit_rows(http_env, tenant.user.id) == 1


async def test_rotation_arriving_while_a_replay_is_revoking_gets_nothing(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("race-replay-first")
    stolen = (await http_env.login_ok(tenant))["refresh_token"]
    attacker_token = (await _refresh(http_env, stolen)).json()["data"]["refresh_token"]

    gate = Gate()  # the replay pauses right after revoking the family, before committing
    monkeypatch.setattr(
        SqlAlchemySessionRepository,
        "revoke_family",
        gate.wrap(SqlAlchemySessionRepository.revoke_family),
    )

    victim_replay = asyncio.create_task(_refresh(http_env, stolen))
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    attacker = asyncio.create_task(_refresh(http_env, attacker_token))
    await asyncio.sleep(0.5)
    gate.release.set()
    replay_response, attacker_response = await asyncio.wait_for(
        asyncio.gather(victim_replay, attacker), 30
    )

    assert replay_response.status_code == 404
    assert attacker_response.status_code == 404
    assert await _live_sessions(http_env, tenant.user.id) == 0
    assert await _reuse_audit_rows(http_env, tenant.user.id) == 1


async def test_ungated_replays_and_rotations_fired_together_never_leave_a_live_session(
    http_env,
) -> None:
    """No gates: every round fires the attacker's rotation and the victim's replay at the
    same instant on separate connections, as real clients would."""
    for round_number in range(12):
        tenant = await http_env.create_tenant(f"race-free-{round_number}")
        stolen = (await http_env.login_ok(tenant))["refresh_token"]
        attacker_token = (await _refresh(http_env, stolen)).json()["data"]["refresh_token"]

        responses = await asyncio.wait_for(
            asyncio.gather(
                _refresh(http_env, attacker_token),
                _refresh(http_env, stolen),
                _refresh(http_env, attacker_token),
            ),
            30,
        )

        assert responses[1].status_code == 404
        for response in responses:
            if response.status_code == 200:
                token = response.json()["data"]["refresh_token"]
                assert (await _refresh(http_env, token)).status_code == 404
        assert await _live_sessions(http_env, tenant.user.id) == 0, f"round {round_number}"
        assert await _reuse_audit_rows(http_env, tenant.user.id) >= 1


# --- C2: password reset vs. session creation ---------------------------------------------------


async def test_rotation_racing_a_password_reset_leaves_no_live_session(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("race-reset")
    refresh_token = (await http_env.login_ok(tenant))["refresh_token"]
    reset_token = await _issue_reset_token(tenant.user.id)

    gate = Gate()  # the reset pauses right after storing the new password, before revoking
    monkeypatch.setattr(
        PasswordManagementService,
        "_apply_new_password",
        gate.wrap(PasswordManagementService._apply_new_password),
    )

    reset = asyncio.create_task(
        identity_module.password_management_service.reset_password(
            raw_token=reset_token, new_password=NEW_PASSWORD
        )
    )
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    rotation = asyncio.create_task(_refresh(http_env, refresh_token))
    await asyncio.sleep(0.5)  # the rotation runs while the reset is open
    gate.release.set()
    _, rotation_response = await asyncio.wait_for(asyncio.gather(reset, rotation), 30)

    assert await _live_sessions(http_env, tenant.user.id) == 0
    if rotation_response.status_code == 200:
        new_token = rotation_response.json()["data"]["refresh_token"]
        assert (await _refresh(http_env, new_token)).status_code == 404


async def test_password_reset_racing_a_rotation_in_flight_leaves_no_live_session(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("race-reset-2")
    refresh_token = (await http_env.login_ok(tenant))["refresh_token"]
    reset_token = await _issue_reset_token(tenant.user.id)

    gate = Gate()  # the rotation pauses right after claiming the token, before committing
    monkeypatch.setattr(
        SqlAlchemySessionRepository,
        "claim_for_rotation",
        gate.wrap(SqlAlchemySessionRepository.claim_for_rotation),
    )

    rotation = asyncio.create_task(_refresh(http_env, refresh_token))
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    reset = asyncio.create_task(
        identity_module.password_management_service.reset_password(
            raw_token=reset_token, new_password=NEW_PASSWORD
        )
    )
    await asyncio.sleep(0.5)
    gate.release.set()
    await asyncio.wait_for(asyncio.gather(rotation, reset, return_exceptions=True), 30)

    assert await _live_sessions(http_env, tenant.user.id) == 0


async def test_login_with_the_old_password_racing_a_reset_leaves_no_live_session(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("race-reset-login")
    reset_token = await _issue_reset_token(tenant.user.id)

    gate = Gate()
    monkeypatch.setattr(
        PasswordManagementService,
        "_apply_new_password",
        gate.wrap(PasswordManagementService._apply_new_password),
    )

    reset = asyncio.create_task(
        identity_module.password_management_service.reset_password(
            raw_token=reset_token, new_password=NEW_PASSWORD
        )
    )
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    login = asyncio.create_task(http_env.login(tenant, password=PASSWORD))
    await asyncio.sleep(0.5)
    gate.release.set()
    await asyncio.wait_for(asyncio.gather(reset, login, return_exceptions=True), 30)

    assert await _live_sessions(http_env, tenant.user.id) == 0


# --- C2: an MFA challenge is bound to the credential it was issued for ------------------------


async def _fingerprint_now(user_id) -> str:
    async with identity_module._uow_factory() as uow:
        user = await uow.users.get_by_id(user_id)
    return identity_module.authentication_service._credential_fingerprint(user)


async def _complete(user_id, fingerprint):
    return await identity_module.authentication_service.complete_mfa_challenge(
        user_id=user_id,
        ip_address="198.51.100.10",
        device_info=None,
        remember_me=False,
        credential_fingerprint=fingerprint,
    )


async def test_mfa_challenge_from_before_a_password_reset_cannot_be_completed(http_env) -> None:
    tenant = await http_env.create_tenant("mfa-reset")
    issued_with = await _fingerprint_now(tenant.user.id)
    await identity_module.password_management_service.reset_password(
        raw_token=await _issue_reset_token(tenant.user.id), new_password=NEW_PASSWORD
    )

    with pytest.raises(InvalidCredentialsError):
        await _complete(tenant.user.id, issued_with)
    assert await _live_sessions(http_env, tenant.user.id) == 0

    # A challenge issued against the new password still works.
    await _complete(tenant.user.id, await _fingerprint_now(tenant.user.id))
    assert await _live_sessions(http_env, tenant.user.id) == 1


async def test_mfa_completion_racing_a_password_reset_leaves_no_live_session(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("mfa-reset-race")
    issued_with = await _fingerprint_now(tenant.user.id)
    reset_token = await _issue_reset_token(tenant.user.id)

    gate = Gate()  # the reset pauses holding the user row, new password written, not committed
    monkeypatch.setattr(
        PasswordManagementService,
        "_apply_new_password",
        gate.wrap(PasswordManagementService._apply_new_password),
    )
    reset = asyncio.create_task(
        identity_module.password_management_service.reset_password(
            raw_token=reset_token, new_password=NEW_PASSWORD
        )
    )
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    completion = asyncio.create_task(_complete(tenant.user.id, issued_with))
    await asyncio.sleep(0.5)
    gate.release.set()
    _, completion_result = await asyncio.wait_for(
        asyncio.gather(reset, completion, return_exceptions=True), 30
    )

    assert isinstance(completion_result, InvalidCredentialsError), completion_result
    assert await _live_sessions(http_env, tenant.user.id) == 0


# --- logout / session revocation vs. rotation (found during the audit remediation) -------------


@pytest.mark.parametrize("end_login", ["logout", "revoke_session"])
async def test_ending_a_login_while_it_is_being_rotated_leaves_nothing_alive(
    http_env, monkeypatch, end_login
) -> None:
    tenant = await http_env.create_tenant(f"race-{end_login.replace('_', '-')}")
    tokens = await http_env.login_ok(tenant)
    async with http_env.make_uow() as uow:
        session_id = (
            await uow.session.execute(
                text("SELECT id FROM identity.sessions WHERE user_id = :u"), {"u": tenant.user.id}
            )
        ).scalar_one()

    gate = Gate()  # the rotation pauses after claiming, before inserting its successor
    monkeypatch.setattr(
        SqlAlchemySessionRepository,
        "claim_for_rotation",
        gate.wrap(SqlAlchemySessionRepository.claim_for_rotation),
    )
    rotation = asyncio.create_task(_refresh(http_env, tokens["refresh_token"]))
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    service = identity_module.authentication_service
    if end_login == "logout":
        ending = asyncio.create_task(service.logout(raw_refresh_token=tokens["refresh_token"]))
    else:
        ending = asyncio.create_task(
            service.revoke_session(user_id=tenant.user.id, session_id=session_id)
        )
    await asyncio.sleep(0.5)
    gate.release.set()
    rotation_response, _ = await asyncio.wait_for(asyncio.gather(rotation, ending), 30)

    assert await _live_sessions(http_env, tenant.user.id) == 0
    if rotation_response.status_code == 200:
        successor = rotation_response.json()["data"]["refresh_token"]
        assert (await _refresh(http_env, successor)).status_code == 404
