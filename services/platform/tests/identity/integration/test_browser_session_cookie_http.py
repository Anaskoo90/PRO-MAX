"""C12: browser sessions keep the refresh token in an HttpOnly cookie (real app, real
PostgreSQL + Redis). Covers the cookie attributes, rotation and replay through the cookie,
the CSRF defences, logout and revocation, the migration of an old stored session and the
unchanged JSON-body contract for clients that do not opt in."""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import random
from http.cookies import SimpleCookie

import httpx
import pytest
from app.main import app
from sqlalchemy import text

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

WEB_ORIGIN = "http://localhost:5173"  # WEB_APP_BASE_URL in the test environment
COOKIE = "__Secure-gd_refresh"
BROWSER = {"X-GuildDesk-Auth": "cookie", "Origin": WEB_ORIGIN, "Sec-Fetch-Site": "same-site"}


def _browser() -> httpx.AsyncClient:
    ip = f"10.{random.randint(1, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
    transport = httpx.ASGITransport(app=app, client=(ip, 5555))
    # https: httpx, like a browser, only sends a Secure cookie over HTTPS.
    return httpx.AsyncClient(transport=transport, base_url="https://api.test")


def _set_cookie(response: httpx.Response) -> SimpleCookie:
    jar = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        jar.load(header)
    return jar


async def _login(client, tenant, headers=BROWSER):
    return await client.post(
        f"{API}/auth/login",
        json={"org_slug": tenant.slug, "email": tenant.email, "password": PASSWORD},
        headers=headers,
    )


async def _refresh(client, headers=BROWSER, body=None):
    return await client.post(f"{API}/auth/refresh", json=body, headers=headers)


async def _live(env, user_id) -> int:
    async with env.make_uow() as uow:
        return (await uow.session.execute(
            text("SELECT count(*) FROM identity.sessions WHERE user_id = :u AND revoked_at IS NULL"),
            {"u": user_id},
        )).scalar_one()


# --- the token never reaches JavaScript ---------------------------------------------------------


async def test_cookie_login_puts_the_refresh_token_only_in_an_httponly_cookie(http_env) -> None:
    tenant = await http_env.create_tenant("cookie-login")
    async with _browser() as browser:
        response = await _login(browser, tenant)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["refresh_token"] is None  # nothing for a script to read
    assert body["access_token"]
    morsel = _set_cookie(response)[COOKIE]
    assert morsel.value and morsel.value not in response.text
    assert morsel["httponly"] and morsel["secure"]
    assert morsel["samesite"].lower() == "strict"
    assert morsel["path"] == "/api/v1/auth"
    assert 11 * 3600 < int(morsel["max-age"]) <= 12 * 3600  # the session's own lifetime


async def test_the_cookie_rotates_and_a_replayed_cookie_ends_the_login(http_env) -> None:
    tenant = await http_env.create_tenant("cookie-rotate")
    async with _browser() as browser:
        await _login(browser, tenant)
        first = browser.cookies.get(COOKIE)
        rotated = await _refresh(browser)
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["data"]["refresh_token"] is None
        second = browser.cookies.get(COOKIE)
        assert second and second != first

    async with _browser() as attacker:  # someone replays the old cookie value
        attacker.cookies.set(COOKIE, first, domain="api.test", path="/api/v1/auth")
        replay = await _refresh(attacker)
        assert replay.status_code == 404
        assert _set_cookie(replay)[COOKIE]["max-age"] == "0"  # told to drop it
    assert await _live(http_env, tenant.user.id) == 0  # strict reuse policy: family revoked


# --- CSRF -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"X-GuildDesk-Auth": "cookie", "Origin": "https://evil.example"},
        {"X-GuildDesk-Auth": "cookie"},  # no Origin
        {"X-GuildDesk-Auth": "cookie", "Origin": WEB_ORIGIN, "Sec-Fetch-Site": "cross-site"},
        {"X-GuildDesk-Auth": "cookie", "Origin": "http://localhost:5173.evil.example"},
    ],
    ids=["foreign-origin", "no-origin", "cross-site-fetch", "origin-prefix-trick"],
)
async def test_cross_site_cookie_requests_are_refused_and_change_nothing(http_env, headers) -> None:
    tenant = await http_env.create_tenant("cookie-csrf")
    async with _browser() as browser:
        await _login(browser, tenant)
        cookie_before = browser.cookies.get(COOKIE)

        refresh = await _refresh(browser, headers=headers)
        logout = await browser.post(f"{API}/auth/logout", headers=headers)
        login = await _login(browser, tenant, headers=headers)  # login CSRF

        assert refresh.status_code == logout.status_code == login.status_code == 403
        assert not _set_cookie(refresh) and not _set_cookie(logout) and not _set_cookie(login)
        assert await _live(http_env, tenant.user.id) == 1  # no rotation, no logout, no new login
        assert browser.cookies.get(COOKIE) == cookie_before
        assert (await _refresh(browser)).status_code == 200  # the real page still works


async def test_without_the_cookie_mode_header_the_cookie_is_never_read(http_env) -> None:
    """A plain cross-site form post carries the cookie (if SameSite were weaker) but cannot
    set custom headers: such a request must not be able to use the cookie at all."""
    tenant = await http_env.create_tenant("cookie-noheader")
    async with _browser() as browser:
        await _login(browser, tenant)
        response = await browser.post(f"{API}/auth/refresh", headers={"Origin": WEB_ORIGIN})
        assert response.status_code == 404
        logout = await browser.post(f"{API}/auth/logout", headers={"Origin": WEB_ORIGIN})
        assert logout.status_code == 204
    assert await _live(http_env, tenant.user.id) == 1


# --- logout, revocation, migration, compatibility -----------------------------------------------


async def test_logout_through_the_cookie_ends_the_login_and_clears_the_cookie(http_env) -> None:
    tenant = await http_env.create_tenant("cookie-logout")
    async with _browser() as browser:
        await _login(browser, tenant)
        old = browser.cookies.get(COOKIE)
        response = await browser.post(f"{API}/auth/logout", headers=BROWSER)
        assert response.status_code == 204
        assert _set_cookie(response)[COOKIE]["max-age"] == "0"
    assert await _live(http_env, tenant.user.id) == 0
    async with _browser() as other:
        other.cookies.set(COOKIE, old, domain="api.test", path="/api/v1/auth")
        assert (await _refresh(other)).status_code == 404


async def test_a_revoked_session_cookie_is_refused_and_cleared(http_env) -> None:
    tenant = await http_env.create_tenant("cookie-revoked")
    async with _browser() as browser:
        login = (await _login(browser, tenant)).json()
        auth = {"Authorization": f"Bearer {login['access_token']}"}
        sessions = (await browser.get(f"{API}/auth/sessions", headers=auth)).json()["data"]
        assert (await browser.delete(f"{API}/auth/sessions/{sessions[0]['id']}", headers=auth)).status_code == 204
        response = await _refresh(browser)
        assert response.status_code == 404
        assert _set_cookie(response)[COOKIE]["max-age"] == "0"


async def test_an_old_stored_session_migrates_into_the_cookie_once(http_env) -> None:
    tenant = await http_env.create_tenant("cookie-migrate")
    async with _browser() as legacy:
        legacy_tokens = (await _login(legacy, tenant, headers={})).json()  # old web build
    assert legacy_tokens["refresh_token"]

    async with _browser() as browser:
        migrated = await _refresh(browser, body={"refresh_token": legacy_tokens["refresh_token"]})
        assert migrated.status_code == 200, migrated.text
        assert migrated.json()["data"]["refresh_token"] is None
        assert browser.cookies.get(COOKIE)
        assert (await _refresh(browser)).status_code == 200  # the cookie now carries the login
    assert await _live(http_env, tenant.user.id) == 1


async def test_clients_that_do_not_opt_in_keep_the_json_contract(http_env) -> None:
    tenant = await http_env.create_tenant("cookie-legacy")
    async with _browser() as client:
        login = await _login(client, tenant, headers={})
        assert login.json()["refresh_token"] and not _set_cookie(login)
        refreshed = await _refresh(client, headers={}, body={"refresh_token": login.json()["refresh_token"]})
        assert refreshed.status_code == 200
        assert refreshed.json()["data"]["refresh_token"] and not _set_cookie(refreshed)
        missing = await _refresh(client, headers={}, body={})
        assert missing.status_code == 404


async def test_mfa_verification_refuses_a_cross_site_cookie_request_before_checking_anything(http_env) -> None:
    async with _browser() as browser:
        response = await browser.post(
            f"{API}/auth/mfa/verify",
            json={"challenge_token": "x", "code": "123456"},
            headers={"X-GuildDesk-Auth": "cookie", "Origin": "https://evil.example"},
        )
    assert response.status_code == 403


# --- L2 / L3 (audit) -----------------------------------------------------------------------------


async def _me(client, access_token) -> str:
    r = await client.get(f"{API}/users/me", headers={"Authorization": f"Bearer {access_token}"})
    return r.json()["data"]["email"]


async def test_a_body_token_cannot_replace_the_login_held_in_the_cookie(http_env) -> None:
    victim = await http_env.create_tenant("l2-victim")
    attacker = await http_env.create_tenant("l2-attacker")
    attacker_token = (await http_env.login_ok(attacker))["refresh_token"]
    async with _browser() as browser:
        await _login(browser, victim)
        response = await _refresh(browser, body={"refresh_token": attacker_token})
        assert response.status_code == 200, response.text
        assert await _me(browser, response.json()["data"]["access_token"]) == victim.email
        # The cookie still belongs to the victim's login.
        again = await _refresh(browser)
        assert await _me(browser, again.json()["data"]["access_token"]) == victim.email
    # The attacker's token was not spent through the victim's browser either.
    assert (await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": attacker_token})).status_code == 200


async def test_logging_in_again_ends_the_login_the_cookie_held_and_nothing_else(http_env) -> None:
    tenant = await http_env.create_tenant("l3-relogin")
    other_device = await http_env.login_ok(tenant)
    async with _browser() as browser:
        await _login(browser, tenant)
        first_cookie = browser.cookies.get(COOKIE)
        await _login(browser, tenant)
        assert browser.cookies.get(COOKIE) != first_cookie
        assert (await _refresh(browser)).status_code == 200  # the new login works
    async with _browser() as replay:
        replay.cookies.set(COOKIE, first_cookie, domain="api.test", path="/api/v1/auth")
        assert (await _refresh(replay)).status_code == 404  # the replaced login is over
    # Unrelated logins of the same user are untouched.
    assert (await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": other_device["refresh_token"]})).status_code == 200


async def test_switching_accounts_in_one_browser_ends_only_the_previous_cookie_login(http_env) -> None:
    alice = await http_env.create_tenant("l3-alice")
    bob = await http_env.create_tenant("l3-bob")
    alice_phone = await http_env.login_ok(alice)
    async with _browser() as browser:
        await _login(browser, alice)
        alice_cookie = browser.cookies.get(COOKIE)
        await _login(browser, bob)
        assert await _me(browser, (await _refresh(browser)).json()["data"]["access_token"]) == bob.email
    async with _browser() as replay:
        replay.cookies.set(COOKIE, alice_cookie, domain="api.test", path="/api/v1/auth")
        assert (await _refresh(replay)).status_code == 404
    assert (await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": alice_phone["refresh_token"]})).status_code == 200


async def test_a_failed_login_does_not_end_the_login_held_in_the_cookie(http_env) -> None:
    tenant = await http_env.create_tenant("l3-failed")
    async with _browser() as browser:
        await _login(browser, tenant)
        bad = await browser.post(
            f"{API}/auth/login",
            json={"org_slug": tenant.slug, "email": tenant.email, "password": "wrong-password"},
            headers=BROWSER,
        )
        assert bad.status_code != 200
        assert (await _refresh(browser)).status_code == 200
