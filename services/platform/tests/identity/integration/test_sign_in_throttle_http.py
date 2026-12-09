"""Sign-in limits per account and source (LoginThrottle), through the real app on
PostgreSQL + Redis.

They replace the account-wide lock, which let anyone who knew an organization and an email
lock its owner out for 15 minutes, before the password was even checked, and told them the
account existed.
"""

# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio
import random
import time
import uuid

import httpx
import pytest
from app.identity.application.security import LoginThrottle
from app.main import app, identity_module

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

THROTTLED = "Too many sign-in attempts. Please try again later."


def other_ip_client() -> httpx.AsyncClient:
    ip = f"172.{random.randint(16, 31)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(ip, 5555)), base_url="http://testserver"
    )


async def attempt(client, slug: str, email: str, password: str) -> httpx.Response:
    return await client.post(
        f"{API}/auth/login", json={"org_slug": slug, "email": email, "password": password}
    )


async def test_a_stranger_cannot_lock_the_owner_out(http_env) -> None:
    owner = await http_env.create_tenant("thr-owner")
    for _ in range(5):
        wrong = await attempt(http_env.client, owner.slug, owner.email, "wrong-password-1A!")
        assert wrong.json()["message"] == "Email or password is incorrect"
    blocked = await attempt(http_env.client, owner.slug, owner.email, PASSWORD)
    assert blocked.status_code == 403 and blocked.json()["message"] == THROTTLED

    async with other_ip_client() as owner_device:  # the real owner, elsewhere
        ok = await attempt(owner_device, owner.slug, owner.email, PASSWORD)
    assert ok.status_code == 200


async def test_the_account_is_never_locked_in_the_database(http_env) -> None:
    owner = await http_env.create_tenant("thr-nolock")
    for _ in range(8):
        await attempt(http_env.client, owner.slug, owner.email, "wrong-password-1A!")
    async with http_env.make_uow() as uow:
        user = await uow.users.get_by_id(owner.user.id)
    assert user.locked_until is None
    assert user.failed_login_attempts == 0  # failures live in the throttle, not the user row


async def test_unknown_and_known_emails_are_throttled_identically(http_env) -> None:
    owner = await http_env.create_tenant("thr-enum")
    ghost = f"ghost-{uuid.uuid4().hex[:8]}@example.com"
    answers = {}
    for email in (owner.email, ghost):
        seen = [
            (await attempt(http_env.client, owner.slug, email, "wrong-password-1A!"))
            for _ in range(6)
        ]
        answers[email] = [(r.status_code, r.json()["message"]) for r in seen]
    assert answers[owner.email] == answers[ghost]
    assert answers[ghost][-1] == (403, THROTTLED)
    assert answers[ghost][0] == (422, "Email or password is incorrect")


async def test_unknown_emails_cost_the_same_hashing_time(http_env) -> None:
    owner = await http_env.create_tenant("thr-timing")

    async def timed(email: str) -> float:
        async with other_ip_client() as client:
            start = time.perf_counter()
            await attempt(client, owner.slug, email, "wrong-password-1A!")
            return time.perf_counter() - start

    known = sorted([await timed(owner.email) for _ in range(3)])[1]
    unknown = sorted([await timed(f"ghost-{uuid.uuid4().hex[:6]}@example.com") for _ in range(3)])[
        1
    ]
    # Without the dummy hash an unknown email skips argon2 entirely (a large, stable gap).
    assert unknown > known * 0.5


async def test_concurrent_guesses_cannot_exceed_the_limit(http_env) -> None:
    owner = await http_env.create_tenant("thr-race")
    results = await asyncio.gather(
        *[
            attempt(http_env.client, owner.slug, owner.email, "wrong-password-1A!")
            for _ in range(12)
        ]
    )
    wrong = sum(1 for r in results if r.json()["message"] == "Email or password is incorrect")
    throttled = sum(1 for r in results if r.json()["message"] == THROTTLED)
    assert (wrong, throttled) == (5, 7)  # nothing else: no 409 from row contention


async def test_a_successful_sign_in_resets_that_source(http_env) -> None:
    owner = await http_env.create_tenant("thr-reset")
    for _ in range(4):
        await attempt(http_env.client, owner.slug, owner.email, "wrong-password-1A!")
    assert (await attempt(http_env.client, owner.slug, owner.email, PASSWORD)).status_code == 200
    for _ in range(4):
        again = await attempt(http_env.client, owner.slug, owner.email, "wrong-password-1A!")
        assert again.json()["message"] == "Email or password is incorrect"


async def test_distributed_guessing_is_capped_per_account(http_env, monkeypatch) -> None:
    # Same logic as production with a small account-wide cap, so the test stays fast.
    from app.identity.application.security import BruteForcePolicy

    throttle = LoginThrottle(
        store=identity_module.security_service.brute_force_guard._store,
        per_account=BruteForcePolicy(max_attempts_per_window=6, window_seconds=3600),
    )
    monkeypatch.setattr(identity_module.authentication_service, "_login_throttle", throttle)
    owner = await http_env.create_tenant("thr-dist")
    for _ in range(3):  # three sources, two guesses each: under the per-source limit
        async with other_ip_client() as client:
            for _ in range(2):
                await attempt(client, owner.slug, owner.email, "wrong-password-1A!")
    async with other_ip_client() as client:
        capped = await attempt(client, owner.slug, owner.email, PASSWORD)
    assert capped.status_code == 403 and capped.json()["message"] == THROTTLED


async def test_the_per_ip_limit_still_applies(http_env) -> None:
    owners = [await http_env.create_tenant(f"thr-ip{i}") for i in range(5)]
    codes = []
    for owner in owners:  # 5 different accounts x 5 attempts from one IP = 25 > 20
        for _ in range(5):
            codes.append(
                (
                    await attempt(http_env.client, owner.slug, owner.email, "wrong-password-1A!")
                ).status_code
            )
    assert codes[:20].count(403) == 0
    assert 403 in codes[20:]
