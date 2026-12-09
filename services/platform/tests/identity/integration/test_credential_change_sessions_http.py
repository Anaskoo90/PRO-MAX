"""M2: changing a credential ends every other login (real app, PostgreSQL, Redis).

A refresh token stolen before the change must not obtain new tokens afterwards, also when
its rotation races the change. The login that made the change is kept: it just proved the
current password (and holds a live access token for this very session).
"""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio

import pyotp
import pytest
from app.identity.application.password_management import PasswordManagementService
from app.identity.infrastructure.repositories import SqlAlchemySessionRepository
from sqlalchemy import text

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NEW_PASSWORD = "Brand-New-Passphrase-77!"
GATE_TIMEOUT = 10


async def _refresh(env, token):
    return await env.client.post(f"{API}/auth/refresh", json={"refresh_token": token})


async def _change_password(env, tokens, new=NEW_PASSWORD):
    return await env.client.post(
        f"{API}/users/me/password/change",
        headers=env.bearer(tokens),
        json={"current_password": PASSWORD, "new_password": new},
    )


async def _audit(env, user_id, action) -> list:
    async with env.make_uow() as uow:
        return (
            await uow.session.execute(
                text("SELECT metadata FROM identity.audit_logs WHERE actor_user_id = :u AND action = :a"),
                {"u": user_id, "a": action},
            )
        ).scalars().all()


class Gate:
    def __init__(self):
        self.reached, self.release = asyncio.Event(), asyncio.Event()

    def wrap(self, original):
        gate = self

        async def wrapper(*args, **kwargs):
            result = await original(*args, **kwargs)
            if not gate.reached.is_set():
                gate.reached.set()
                await asyncio.wait_for(gate.release.wait(), GATE_TIMEOUT)
            return result

        return wrapper


async def test_a_stolen_refresh_token_is_useless_after_a_password_change(http_env) -> None:
    tenant = await http_env.create_tenant("pwchange-stolen")
    stolen = await http_env.login_ok(tenant)  # the attacker's copy (other device)
    mine = await http_env.login_ok(tenant)

    assert (await _change_password(http_env, mine)).status_code == 204

    assert (await _refresh(http_env, stolen["refresh_token"])).status_code == 404
    me = await http_env.client.get(f"{API}/users/me", headers=http_env.bearer(stolen))
    assert me.status_code == 401
    # The login that changed the password keeps working.
    assert (await _refresh(http_env, mine["refresh_token"])).status_code == 200
    records = await _audit(http_env, tenant.user.id, "other_sessions_revoked_after_password_change")
    assert records == [{"revoked_sessions": 1, "kept_current_login": True}]


async def test_a_rotation_in_flight_during_a_password_change_does_not_survive(http_env, monkeypatch) -> None:
    tenant = await http_env.create_tenant("pwchange-race-1")
    stolen = await http_env.login_ok(tenant)
    mine = await http_env.login_ok(tenant)
    gate = Gate()  # the attacker's rotation pauses after claiming, before committing its successor
    monkeypatch.setattr(
        SqlAlchemySessionRepository, "claim_for_rotation", gate.wrap(SqlAlchemySessionRepository.claim_for_rotation)
    )

    rotation = asyncio.create_task(_refresh(http_env, stolen["refresh_token"]))
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    change = asyncio.create_task(_change_password(http_env, mine))
    await asyncio.sleep(0.5)
    gate.release.set()
    rotation_response, change_response = await asyncio.wait_for(asyncio.gather(rotation, change), 30)

    assert change_response.status_code == 204
    if rotation_response.status_code == 200:
        successor = rotation_response.json()["data"]["refresh_token"]
        assert (await _refresh(http_env, successor)).status_code == 404


async def test_a_rotation_arriving_during_a_password_change_gets_nothing(http_env, monkeypatch) -> None:
    tenant = await http_env.create_tenant("pwchange-race-2")
    stolen = await http_env.login_ok(tenant)
    mine = await http_env.login_ok(tenant)
    gate = Gate()  # the change pauses holding the user row, new password written, not committed
    monkeypatch.setattr(
        PasswordManagementService, "_apply_new_password", gate.wrap(PasswordManagementService._apply_new_password)
    )

    change = asyncio.create_task(_change_password(http_env, mine))
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    rotation = asyncio.create_task(_refresh(http_env, stolen["refresh_token"]))
    await asyncio.sleep(0.5)
    gate.release.set()
    change_response, rotation_response = await asyncio.wait_for(asyncio.gather(change, rotation), 30)

    assert change_response.status_code == 204
    assert rotation_response.status_code == 404


async def test_two_concurrent_password_changes_cannot_both_win(http_env) -> None:
    tenant = await http_env.create_tenant("pwchange-twice")
    a = await http_env.login_ok(tenant)
    b = await http_env.login_ok(tenant)

    responses = await asyncio.gather(
        _change_password(http_env, a, "First-New-Passphrase-11!"),
        _change_password(http_env, b, "Second-New-Passphrase-22!"),
    )

    statuses = sorted(r.status_code for r in responses)
    assert 204 in statuses
    async with http_env.make_uow() as uow:
        live = (
            await uow.session.execute(
                text("SELECT count(*) FROM identity.sessions WHERE user_id = :u AND revoked_at IS NULL"),
                {"u": tenant.user.id},
            )
        ).scalar_one()
    assert live <= 1  # never both logins left alive


async def test_enabling_and_disabling_mfa_end_other_logins(http_env) -> None:
    tenant = await http_env.create_tenant("mfa-change")
    stolen = await http_env.login_ok(tenant)
    mine = await http_env.login_ok(tenant)

    enroll = (await http_env.client.post(f"{API}/users/me/mfa/totp/enroll", headers=http_env.bearer(mine))).json()["data"]
    totp = pyotp.TOTP(enroll["secret"])
    confirm = await http_env.client.post(
        f"{API}/users/me/mfa/totp/confirm", headers=http_env.bearer(mine),
        json={"factor_id": enroll["factor_id"], "code": totp.now()},
    )
    assert confirm.status_code == 200, confirm.text
    assert (await _refresh(http_env, stolen["refresh_token"])).status_code == 404
    rotated = await _refresh(http_env, mine["refresh_token"])
    assert rotated.status_code == 200  # the enabling login stays

    other = await http_env.login(tenant)  # a new login now gets an MFA challenge
    assert "mfa_challenge_token" in other.json()

    recovery = confirm.json()["data"]["recovery_codes"][0]
    current = rotated.json()["data"]
    disable = await http_env.client.post(
        f"{API}/users/me/mfa/disable", headers=http_env.bearer(current), json={"code": recovery}
    )
    assert disable.status_code == 204, disable.text
    assert await _audit(http_env, tenant.user.id, "other_sessions_revoked_after_mfa_enabled")
    assert await _audit(http_env, tenant.user.id, "other_sessions_revoked_after_mfa_disabled")
