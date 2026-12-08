"""Races between refresh-token rotation and the operations that must end a login.

Real application, real PostgreSQL, independent transactions. Each test pauses one
operation at a precise point with an asyncio gate (monkeypatched around the real
code), runs the other operation concurrently, then releases the gate. The pause
points are the ones where the vulnerable implementation let a new session escape:

* a replay of a rotated token racing the attacker's own rotation (review C1):
  the family revocation ran on a snapshot that did not contain the session the
  rotation was inserting, so it survived and no incident was recorded;

Every gated wait has a timeout, so a lock-ordering bug shows up as a failure,
not a hung suite.
"""

# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio

import pytest
from app.identity.infrastructure.repositories import SqlAlchemySessionRepository
from sqlalchemy import text

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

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
