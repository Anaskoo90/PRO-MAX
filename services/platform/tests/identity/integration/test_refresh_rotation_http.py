# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness (see the other *_http tests).
"""P0-2 regression: refresh-token rotation, reuse detection and family revocation.

Real app, real routes, real PostgreSQL (http_harness). These tests pin the
behaviour that was missing: a refresh token is single-use, an already rotated
token that is presented again is a reuse (replay) and revokes the whole token
family, concurrent duplicates never produce two live sessions, and logout /
explicit revocation end the whole family. Every failure stays the generic
404 "Session was not found" (no oracle, no API contract change).

Strict policy (no grace window): a concurrent duplicate or a retry after a lost
response is indistinguishable from a replay and also revokes the family. The
web client coordinates refreshes (single-flight + Web Locks) to make this rare;
it cannot be eliminated entirely.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _refresh(env, refresh_token: str):
    return await env.client.post(f"{API}/auth/refresh", json={"refresh_token": refresh_token})


async def _rotate(env, refresh_token: str) -> dict:
    response = await _refresh(env, refresh_token)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _me_status(env, access_token: str) -> int:
    response = await env.client.get(
        f"{API}/users/me", headers={"Authorization": f"Bearer {access_token}"}
    )
    return response.status_code


async def _active_sessions(env, user_id) -> int:
    async with env.make_uow() as uow:
        result = await uow.session.execute(
            text(
                "SELECT count(*) FROM identity.sessions WHERE user_id = :u AND revoked_at IS NULL"
            ),
            {"u": user_id},
        )
        return result.scalar_one()


async def _reuse_audit_rows(env, user_id) -> int:
    async with env.make_uow() as uow:
        result = await uow.session.execute(
            text(
                "SELECT count(*) FROM identity.audit_logs WHERE actor_user_id = :u "
                "AND category = 'authentication' AND action = 'refresh_token_reuse_detected'"
            ),
            {"u": user_id},
        )
        return result.scalar_one()


# --- normal rotation -----------------------------------------------------------


async def test_normal_rotation_replaces_the_token_and_the_old_one_stops_working(http_env) -> None:
    tenant = await http_env.create_tenant("rot")
    first = await http_env.login_ok(tenant)

    second = await _rotate(http_env, first["refresh_token"])

    assert second["refresh_token"] != first["refresh_token"]
    assert await _me_status(http_env, second["access_token"]) == 200
    assert await _active_sessions(http_env, tenant.user.id) == 1


# --- reuse detection -----------------------------------------------------------


async def test_reusing_a_rotated_token_is_refused_and_revokes_the_whole_family(http_env) -> None:
    tenant = await http_env.create_tenant("reuse")
    first = await http_env.login_ok(tenant)
    second = await _rotate(http_env, first["refresh_token"])

    replay = await _refresh(http_env, first["refresh_token"])  # the already rotated token

    assert replay.status_code == 404
    assert replay.json()["message"] == "Session was not found"  # unchanged generic contract
    # The legitimate holder's newest session is revoked too: refresh and access token both dead.
    assert (await _refresh(http_env, second["refresh_token"])).status_code == 404
    assert await _me_status(http_env, second["access_token"]) == 401
    assert await _active_sessions(http_env, tenant.user.id) == 0


async def test_the_revocation_is_persisted_even_though_the_request_ends_in_an_error(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("persist")
    first = await http_env.login_ok(tenant)
    second = await _rotate(http_env, first["refresh_token"])

    assert (await _refresh(http_env, first["refresh_token"])).status_code == 404

    # A brand new request/connection sees the revoked state (it was committed, not rolled back).
    assert (await _refresh(http_env, second["refresh_token"])).status_code == 404
    assert await _active_sessions(http_env, tenant.user.id) == 0


async def test_reuse_detection_writes_one_durable_audit_record_not_one_per_replay(http_env) -> None:
    tenant = await http_env.create_tenant("audit")
    first = await http_env.login_ok(tenant)
    await _rotate(http_env, first["refresh_token"])

    for _ in range(3):
        assert (await _refresh(http_env, first["refresh_token"])).status_code == 404

    assert await _reuse_audit_rows(http_env, tenant.user.id) == 1


async def test_a_replay_of_a_rotated_token_never_leaks_what_made_it_a_replay(http_env) -> None:
    tenant = await http_env.create_tenant("oracle")
    first = await http_env.login_ok(tenant)
    await _rotate(http_env, first["refresh_token"])
    unknown = await _refresh(http_env, "totally-made-up-refresh-token-value")

    replay = await _refresh(http_env, first["refresh_token"])

    assert (replay.status_code, replay.json()["message"]) == (
        unknown.status_code,
        unknown.json()["message"],
    )
    assert first["refresh_token"] not in replay.text


# --- concurrency ---------------------------------------------------------------


async def test_concurrent_duplicate_refreshes_yield_one_success_and_never_two_live_sessions(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("race")
    tokens = await http_env.login_ok(tenant)

    responses = await asyncio.gather(
        *[_refresh(http_env, tokens["refresh_token"]) for _ in range(8)]
    )

    statuses = sorted(r.status_code for r in responses)
    assert statuses.count(200) <= 1, f"a refresh token must be spendable once, got {statuses}"
    assert await _active_sessions(http_env, tenant.user.id) <= 1
    # Strict policy: the losers are indistinguishable from replays, so the family ends up revoked.
    assert await _active_sessions(http_env, tenant.user.id) == 0
    # ...and the incident is recorded exactly once, however many losers there were.
    assert await _reuse_audit_rows(http_env, tenant.user.id) == 1


# --- other failure kinds do not cause collateral revocation --------------------


async def test_an_expired_token_is_refused_without_touching_the_users_other_devices(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("expired")
    device_a = await http_env.login_ok(tenant)
    device_b = await http_env.login_ok(tenant)
    async with http_env.make_uow() as uow:
        await uow.session.execute(
            text(
                "UPDATE identity.sessions SET expires_at = now() - interval '1 minute' WHERE id = ("
                "SELECT id FROM identity.sessions WHERE user_id = :u ORDER BY created_at LIMIT 1)"
            ),
            {"u": tenant.user.id},
        )
        await uow.commit()

    assert (await _refresh(http_env, device_a["refresh_token"])).status_code == 404

    assert (await _refresh(http_env, device_b["refresh_token"])).status_code == 200


async def test_a_logged_out_token_is_refused_without_touching_the_users_other_devices(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("loggedout")
    device_a = await http_env.login_ok(tenant)
    device_b = await http_env.login_ok(tenant)
    assert (
        await http_env.client.post(
            f"{API}/auth/logout", json={"refresh_token": device_a["refresh_token"]}
        )
    ).status_code == 204

    assert (await _refresh(http_env, device_a["refresh_token"])).status_code == 404

    assert (await _refresh(http_env, device_b["refresh_token"])).status_code == 200


async def test_reuse_on_one_device_does_not_affect_the_users_other_device(http_env) -> None:
    tenant = await http_env.create_tenant("devices")
    device_a = await http_env.login_ok(tenant)
    device_b = await http_env.login_ok(tenant)
    a_second = await _rotate(http_env, device_a["refresh_token"])

    assert (
        await _refresh(http_env, device_a["refresh_token"])
    ).status_code == 404  # replay on device A

    assert (
        await _refresh(http_env, a_second["refresh_token"])
    ).status_code == 404  # A's family is gone
    assert await _me_status(http_env, device_b["access_token"]) == 200  # B is untouched
    assert (await _refresh(http_env, device_b["refresh_token"])).status_code == 200


# --- logout / explicit revocation end the whole family -------------------------


async def test_logout_with_an_already_rotated_token_still_ends_the_current_session(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("stale-logout")
    first = await http_env.login_ok(tenant)
    second = await _rotate(http_env, first["refresh_token"])

    response = await http_env.client.post(
        f"{API}/auth/logout", json={"refresh_token": first["refresh_token"]}
    )

    assert response.status_code == 204
    assert (await _refresh(http_env, second["refresh_token"])).status_code == 404
    assert await _active_sessions(http_env, tenant.user.id) == 0


async def test_logout_with_an_unknown_token_stays_idempotent(http_env) -> None:
    response = await http_env.client.post(
        f"{API}/auth/logout", json={"refresh_token": "never-issued"}
    )

    assert response.status_code == 204


async def test_revoking_a_session_by_id_ends_its_family(http_env) -> None:
    tenant = await http_env.create_tenant("revoke")
    first = await http_env.login_ok(tenant)
    current = await _rotate(http_env, first["refresh_token"])
    headers = {"Authorization": f"Bearer {current['access_token']}"}
    sessions = (await http_env.client.get(f"{API}/auth/sessions", headers=headers)).json()["data"]
    assert len(sessions) == 1

    response = await http_env.client.delete(
        f"{API}/auth/sessions/{sessions[0]['id']}", headers=headers
    )

    assert response.status_code == 204
    assert (await _refresh(http_env, current["refresh_token"])).status_code == 404


# --- atomicity -------------------------------------------------------------------


async def test_a_failure_while_issuing_the_successor_leaves_the_old_token_usable(
    http_env, monkeypatch
) -> None:
    from app.identity.infrastructure.repositories import SqlAlchemySessionRepository

    tenant = await http_env.create_tenant("atomic")
    tokens = await http_env.login_ok(tenant)
    original_add = SqlAlchemySessionRepository.add
    calls = {"n": 0}

    async def failing_add(self, session):
        calls["n"] += 1
        raise RuntimeError("injected database failure while inserting the successor session")

    monkeypatch.setattr(SqlAlchemySessionRepository, "add", failing_add)
    try:
        failed = await _refresh(http_env, tokens["refresh_token"])
        outcome = failed.status_code
    except RuntimeError:
        outcome = 500
    monkeypatch.setattr(SqlAlchemySessionRepository, "add", original_add)

    assert calls["n"] == 1 and outcome == 500
    # Nothing was half-applied: the old token was not burned, so a retry succeeds.
    assert (await _refresh(http_env, tokens["refresh_token"])).status_code == 200


# --- authentication entry points are unaffected ---------------------------------


async def test_each_login_still_starts_an_independent_session(http_env) -> None:
    tenant = await http_env.create_tenant("logins")
    await http_env.login_ok(tenant)
    await http_env.login_ok(tenant)

    assert await _active_sessions(http_env, tenant.user.id) == 2
    assert uuid.UUID(str(tenant.user.id))  # sanity


# --- review additions ------------------------------------------------------------------------


async def test_logout_with_a_stale_token_does_not_touch_the_users_independent_logins(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("stale-logout-iso")
    device_a = await http_env.login_ok(tenant)
    device_b = await http_env.login_ok(tenant)
    a_current = await _rotate(http_env, device_a["refresh_token"])

    response = await http_env.client.post(
        f"{API}/auth/logout", json={"refresh_token": device_a["refresh_token"]}
    )

    assert response.status_code == 204
    assert (
        await _refresh(http_env, a_current["refresh_token"])
    ).status_code == 404  # A's family ended
    assert await _me_status(http_env, device_b["access_token"]) == 200  # B untouched
    assert (await _refresh(http_env, device_b["refresh_token"])).status_code == 200
    assert await _active_sessions(http_env, tenant.user.id) == 1


async def test_revoking_one_session_by_id_does_not_touch_the_users_other_logins(http_env) -> None:
    tenant = await http_env.create_tenant("revoke-iso")
    device_a = await http_env.login_ok(tenant)
    device_b = await http_env.login_ok(tenant)
    headers_a = {"Authorization": f"Bearer {device_a['access_token']}"}
    sessions = (await http_env.client.get(f"{API}/auth/sessions", headers=headers_a)).json()["data"]
    assert len(sessions) == 2
    a_session = next(x for x in sessions if x.get("is_current"))

    assert (
        await http_env.client.delete(f"{API}/auth/sessions/{a_session['id']}", headers=headers_a)
    ).status_code == 204

    assert (await _refresh(http_env, device_a["refresh_token"])).status_code == 404
    assert (await _refresh(http_env, device_b["refresh_token"])).status_code == 200


async def test_revoking_a_stale_session_id_ends_only_that_login_and_never_another_users(
    http_env,
) -> None:
    mine = await http_env.create_tenant("stale-id")
    other = await http_env.create_tenant("stale-id-other")
    my_login = await http_env.login_ok(mine)
    other_login = await http_env.login_ok(other)
    my_second = await _rotate(http_env, my_login["refresh_token"])
    async with http_env.make_uow() as uow:
        old_id = (
            await uow.session.execute(
                text(
                    "SELECT id FROM identity.sessions WHERE user_id = :u AND rotated_at IS NOT NULL"
                ),
                {"u": mine.user.id},
            )
        ).scalar_one()
        others_id = (
            await uow.session.execute(
                text("SELECT id FROM identity.sessions WHERE user_id = :u"), {"u": other.user.id}
            )
        ).scalar_one()
    headers = {"Authorization": f"Bearer {my_second['access_token']}"}

    # Somebody else's session id is refused and changes nothing.
    assert (
        await http_env.client.delete(f"{API}/auth/sessions/{others_id}", headers=headers)
    ).status_code == 404
    assert (await _refresh(http_env, other_login["refresh_token"])).status_code == 200

    # My own stale id ends my login (its family), nobody else's.
    assert (
        await http_env.client.delete(f"{API}/auth/sessions/{old_id}", headers=headers)
    ).status_code == 204
    assert (await _refresh(http_env, my_second["refresh_token"])).status_code == 404


async def test_reuse_handling_and_organization_suspension_racing_never_deadlock(
    http_env, monkeypatch
) -> None:
    """Lock order is organization row first, session rows after.

    The replay path takes session-row locks and (by design) never an organization lock afterwards,
    so it cannot form a cycle with a suspension, which holds the organization row FOR UPDATE and
    then revokes every session of the organization.
    """
    from app.identity.infrastructure.repositories import SqlAlchemySessionRepository

    tenant = await http_env.create_tenant("lockorder")
    first = await http_env.login_ok(tenant)
    await _rotate(http_env, first["refresh_token"])
    reached, release = asyncio.Event(), asyncio.Event()
    original = SqlAlchemySessionRepository.revoke_family

    async def revoke_then_wait(self, family_id):
        count = await original(
            self, family_id
        )  # session-row lock now held by the replay transaction
        reached.set()
        await asyncio.wait_for(release.wait(), timeout=15)
        return count

    monkeypatch.setattr(SqlAlchemySessionRepository, "revoke_family", revoke_then_wait)

    async def replay():
        return await _refresh(http_env, first["refresh_token"])

    async def suspension():
        await reached.wait()
        async with http_env.make_uow() as uow:
            await uow.organizations.get_by_id_for_update(
                tenant.org_id
            )  # organization lock first...
            await uow.sessions.revoke_all_for_org(
                tenant.org_id
            )  # ...then every session (waits for the replay)
            await uow.commit()

    replay_task = asyncio.create_task(replay())
    suspend_task = asyncio.create_task(suspension())
    await reached.wait()
    await asyncio.sleep(
        0.5
    )  # let the suspension take the organization lock and block on the session row
    release.set()
    replay_response, suspension_result = await asyncio.wait_for(
        asyncio.gather(replay_task, suspend_task, return_exceptions=True), timeout=30
    )

    assert not isinstance(suspension_result, Exception), f"suspension failed: {suspension_result!r}"
    assert not isinstance(replay_response, Exception), f"replay failed: {replay_response!r}"
    assert replay_response.status_code == 404
    assert await _active_sessions(http_env, tenant.user.id) == 0


# --- absolute session lifetime ---------------------------------------------------------------


async def test_a_login_cannot_be_kept_alive_forever_by_rotating(http_env) -> None:
    tenant = await http_env.create_tenant("abs-lifetime")
    first = await http_env.login_ok(tenant)
    current = await _rotate(http_env, first["refresh_token"])
    # Age the whole family past its 7-day absolute lifetime (non remember-me login).
    async with http_env.make_uow() as uow:
        await uow.session.execute(
            text(
                "UPDATE identity.sessions SET created_at = created_at - interval '8 days' "
                "WHERE user_id = :u"
            ),
            {"u": tenant.user.id},
        )
        await uow.commit()

    assert (await _refresh(http_env, current["refresh_token"])).status_code == 404
    assert await _active_sessions(http_env, tenant.user.id) == 0
    assert await _reuse_audit_rows(http_env, tenant.user.id) == 0  # expiry is not an incident


async def test_a_rotated_session_never_outlives_the_family_deadline(http_env) -> None:
    tenant = await http_env.create_tenant("abs-deadline")
    first = await http_env.login_ok(tenant)
    async with http_env.make_uow() as uow:
        await uow.session.execute(
            text(
                "UPDATE identity.sessions SET created_at = now() - interval '6 days 23 hours' "
                "WHERE user_id = :u"
            ),
            {"u": tenant.user.id},
        )
        await uow.commit()

    await _rotate(http_env, first["refresh_token"])

    async with http_env.make_uow() as uow:
        overshoot = (
            await uow.session.execute(
                text(
                    "SELECT s.expires_at - (root.created_at + interval '7 days') "
                    "FROM identity.sessions s JOIN identity.sessions root ON root.id = s.family_id "
                    "WHERE s.user_id = :u AND s.revoked_at IS NULL"
                ),
                {"u": tenant.user.id},
            )
        ).scalar_one()
    assert overshoot.total_seconds() <= 1
