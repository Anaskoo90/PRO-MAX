"""Self-service account changes through the real app (PostgreSQL + Redis): username,
email (two-step, verified) and password, each also exercised the way a browser sends it -
an OPTIONS preflight first, then the real request.

The root cause this suite pins down: a page served from http://127.0.0.1:5173 while only
http://localhost:5173 was allowed got its preflight refused ("Disallowed CORS origin"),
so the browser never sent the POST/PUT at all.
"""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio
import random
import uuid

import httpx
import pytest
from app.identity.domain.entities import User
from app.identity.domain.value_objects import Email
from app.main import app, identity_module
from app.platform_core.api.cors import cors_middleware_options
from app.platform_core.configuration.profiles import EnvironmentProfile
from app.platform_core.security.hashing import PasswordHashingService
from sqlalchemy import text
from starlette.middleware.cors import CORSMiddleware

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NEW_PASSWORD = "Fresh-Passphrase-For-Tests-31!"


# --- helpers -----------------------------------------------------------------------------


class CapturedMail:
    def __init__(self) -> None:
        self.sent: list = []

    async def dispatch(self, request) -> None:
        self.sent.append(request)

    def to(self, address: str) -> list:
        return [m for m in self.sent if m.recipient == address]

    def token_for(self, address: str) -> str:
        (message,) = self.to(address)
        return message.body.split("email_change_token=", 1)[1].strip()


@pytest.fixture
def mail(monkeypatch) -> CapturedMail:
    captured = CapturedMail()
    monkeypatch.setattr(identity_module.email_change_service, "_notification_dispatcher", captured)
    return captured


async def add_member(env, tenant, tag: str) -> tuple[User, str]:
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = User.register(
        org_id=tenant.org_id,
        email=Email(email),
        password_hash=PasswordHashingService().hash(PASSWORD),
        display_name=tag,
    )
    user.verify_email()
    async with env.make_uow() as uow:
        await uow.users.add(user)
        await uow.commit()
    return user, email


async def login_as(env, tenant, email: str, password: str = PASSWORD) -> httpx.Response:
    return await env.client.post(
        f"{API}/auth/login", json={"org_slug": tenant.slug, "email": email, "password": password}
    )


async def tokens_for(env, tenant, email: str) -> dict:
    response = await login_as(env, tenant, email)
    assert response.status_code == 200, response.text
    return response.json()


async def refresh(env, tokens: dict) -> httpx.Response:
    return await env.client.post(
        f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )


async def profile(env, tokens: dict) -> dict:
    response = await env.client.get(f"{API}/users/me", headers=env.bearer(tokens))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def browser_client(environment: EnvironmentProfile = EnvironmentProfile.LOCAL) -> httpx.AsyncClient:
    """The real app behind the real CORS layer, configured exactly as main.py would be
    for a developer whose CORS_ALLOWED_ORIGINS is ["http://localhost:5173"]."""
    options = cors_middleware_options(configured=["http://localhost:5173"], environment=environment)
    asgi = CORSMiddleware(app, **options)
    ip = f"10.{random.randint(1, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi, client=(ip, 5555)), base_url="http://localhost:8000"
    )


def preflight_headers(origin: str, method: str) -> dict:
    return {
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": "authorization,content-type",
    }


# --- 1. preflight, then the real request (the reported bug) --------------------------------


@pytest.mark.parametrize(
    "origin", ["http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173"]
)
async def test_preflight_then_each_account_change_reaches_its_endpoint(
    http_env, mail, origin
) -> None:
    tenant = await http_env.create_tenant("acct-cors")
    tokens = await http_env.login_ok(tenant)
    auth = {**http_env.bearer(tokens), "Origin": origin}
    new_email = f"moved-{uuid.uuid4().hex[:8]}@example.com"
    calls = [
        ("PUT", f"{API}/users/me/username", {"username": f"user-{uuid.uuid4().hex[:6]}"}, 200),
        (
            "POST",
            f"{API}/users/me/email/change",
            {"new_email": new_email, "current_password": PASSWORD},
            202,
        ),
        (
            "POST",
            f"{API}/users/me/password/change",
            {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            204,
        ),
    ]
    async with browser_client() as browser:
        for method, path, body, expected in calls:
            pre = await browser.options(path, headers=preflight_headers(origin, method))
            assert pre.status_code == 200, (path, pre.text)
            assert pre.headers["access-control-allow-origin"] == origin
            assert pre.headers["access-control-allow-credentials"] == "true"
            assert method in pre.headers["access-control-allow-methods"]

            real = await browser.request(method, path, json=body, headers=auth)
            assert real.status_code == expected, (path, real.text)
            assert real.headers["access-control-allow-origin"] == origin
    assert mail.to(new_email)  # the email-change request really ran


@pytest.mark.parametrize(
    "origin",
    ["https://evil.example", "http://localhost:5174", "http://localhost.evil.example:5173"],
)
async def test_preflight_from_a_foreign_origin_is_still_refused(origin) -> None:
    async with browser_client() as browser:
        pre = await browser.options(
            f"{API}/users/me/password/change", headers=preflight_headers(origin, "POST")
        )
    assert pre.status_code == 400
    assert "access-control-allow-origin" not in pre.headers


async def test_production_cors_does_not_add_loopback_aliases() -> None:
    async with browser_client(EnvironmentProfile.PRODUCTION) as browser:
        pre = await browser.options(
            f"{API}/users/me/password/change",
            headers=preflight_headers("http://127.0.0.1:5173", "POST"),
        )
    assert pre.status_code == 400


# --- 2. username -----------------------------------------------------------------------------


async def test_username_change_is_normalized_and_returned_in_the_profile(http_env) -> None:
    tenant = await http_env.create_tenant("acct-user")
    tokens = await http_env.login_ok(tenant)
    response = await http_env.client.put(
        f"{API}/users/me/username",
        json={"username": "  Anas.K_90 "},
        headers=http_env.bearer(tokens),
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["username"] == "anas.k_90"
    assert (await profile(http_env, tokens))["username"] == "anas.k_90"


@pytest.mark.parametrize(
    "username", ["ab", "a" * 33, "-anas", "anas-", "an as", "anas$", "ﬁnance", ""]
)
async def test_invalid_usernames_are_refused_with_422(http_env, username) -> None:
    tenant = await http_env.create_tenant("acct-user-bad")
    tokens = await http_env.login_ok(tenant)
    response = await http_env.client.put(
        f"{API}/users/me/username", json={"username": username}, headers=http_env.bearer(tokens)
    )
    assert response.status_code == 422, response.text
    assert (await profile(http_env, tokens))["username"] is None


async def test_username_is_unique_per_organization_case_insensitively(http_env) -> None:
    tenant = await http_env.create_tenant("acct-dup")
    other, other_email = await add_member(http_env, tenant, "acct-dup-b")
    mine = await http_env.login_ok(tenant)
    theirs = await tokens_for(http_env, tenant, other_email)

    assert (
        await http_env.client.put(
            f"{API}/users/me/username",
            json={"username": "guild.master"},
            headers=http_env.bearer(mine),
        )
    ).status_code == 200
    taken = await http_env.client.put(
        f"{API}/users/me/username",
        json={"username": "Guild.Master"},
        headers=http_env.bearer(theirs),
    )
    assert taken.status_code == 409, taken.text
    assert "already taken" in taken.json()["message"]
    assert (await profile(http_env, theirs))["username"] is None
    # Re-saving your own username is not a conflict.
    again = await http_env.client.put(
        f"{API}/users/me/username", json={"username": "GUILD.MASTER"}, headers=http_env.bearer(mine)
    )
    assert again.status_code == 200


async def test_the_same_username_is_allowed_in_another_organization(http_env) -> None:
    first, second = (
        await http_env.create_tenant("acct-org-a"),
        await http_env.create_tenant("acct-org-b"),
    )
    for tenant in (first, second):
        tokens = await http_env.login_ok(tenant)
        response = await http_env.client.put(
            f"{API}/users/me/username",
            json={"username": "support"},
            headers=http_env.bearer(tokens),
        )
        assert response.status_code == 200, response.text


async def test_concurrent_claims_of_one_username_let_exactly_one_win(http_env) -> None:
    tenant = await http_env.create_tenant("acct-race")
    members = [await add_member(http_env, tenant, f"acct-race-{i}") for i in range(4)]
    tokens = [await tokens_for(http_env, tenant, email) for _, email in members]

    async def claim(t):
        return await http_env.client.put(
            f"{API}/users/me/username", json={"username": "first-come"}, headers=http_env.bearer(t)
        )

    statuses = sorted(r.status_code for r in await asyncio.gather(*(claim(t) for t in tokens)))
    assert statuses == [200, 409, 409, 409], statuses  # the unique index decides; no 500
    async with http_env.make_uow() as uow:
        holders = (
            await uow.session.execute(
                text(
                    "SELECT count(*) FROM identity.users WHERE org_id = :o AND lower(username) = 'first-come'"
                ),
                {"o": tenant.org_id},
            )
        ).scalar_one()
    assert holders == 1


# --- 3. email (request + confirm) ---------------------------------------------------------------


async def test_email_change_needs_confirmation_from_the_new_address(http_env, mail) -> None:
    tenant = await http_env.create_tenant("acct-mail")
    other_device = await http_env.login_ok(tenant)
    mine = await http_env.login_ok(tenant)
    new_email = f"new-{uuid.uuid4().hex[:8]}@example.com"

    requested = await http_env.client.post(
        f"{API}/users/me/email/change",
        json={"new_email": new_email.upper(), "current_password": PASSWORD},
        headers=http_env.bearer(mine),
    )
    assert requested.status_code == 202, requested.text
    assert (await profile(http_env, mine))["email"] == tenant.email  # nothing changed yet
    assert mail.to(tenant.email) and "about to change" in mail.to(tenant.email)[0].subject
    token = mail.token_for(new_email)  # sent to the NEW address only (normalized)
    async with http_env.make_uow() as uow:  # only the hash is stored
        stored = (
            await uow.session.execute(
                text("SELECT count(*) FROM identity.email_change_requests WHERE token_hash = :t"),
                {"t": token},
            )
        ).scalar_one()
    assert stored == 0

    confirmed = await http_env.client.post(
        f"{API}/users/me/email/change/confirm", json={"token": token}, headers=http_env.bearer(mine)
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["data"]["email"] == new_email
    assert (await login_as(http_env, tenant, new_email)).status_code == 200
    assert (await login_as(http_env, tenant, tenant.email)).status_code != 200
    # Every other login ended; this one continues.
    assert (await refresh(http_env, other_device)).status_code != 200
    refreshed = await refresh(http_env, mine)
    assert refreshed.status_code == 200
    mine = refreshed.json()["data"]  # a refresh retires the old access token (PR #3)
    assert any("was changed" in m.subject for m in mail.to(tenant.email))
    # Single use.
    reused = await http_env.client.post(
        f"{API}/users/me/email/change/confirm", json={"token": token}, headers=http_env.bearer(mine)
    )
    assert reused.status_code == 422


async def test_email_change_request_validation(http_env, mail) -> None:
    tenant = await http_env.create_tenant("acct-mail-bad")
    _, colleague_email = await add_member(http_env, tenant, "acct-mail-colleague")
    tokens = await http_env.login_ok(tenant)
    cases = [
        (
            {
                "new_email": f"x-{uuid.uuid4().hex[:6]}@example.com",
                "current_password": "wrong-password",
            },
            422,
            "Current password is incorrect",
        ),
        ({"new_email": "not-an-email", "current_password": PASSWORD}, 422, "valid email"),
        (
            {"new_email": tenant.email.upper(), "current_password": PASSWORD},
            422,
            "already your email",
        ),
        (
            {"new_email": colleague_email, "current_password": PASSWORD},
            409,
            "already used by another account",
        ),
    ]
    for body, status, message in cases:
        response = await http_env.client.post(
            f"{API}/users/me/email/change", json=body, headers=http_env.bearer(tokens)
        )
        assert response.status_code == status, (body, response.text)
        assert message in response.json()["message"]
    assert mail.sent == []  # nothing was sent for a refused request
    assert (await profile(http_env, tokens))["email"] == tenant.email


async def test_an_address_used_in_another_organization_can_be_taken(http_env, mail) -> None:
    elsewhere, here = (
        await http_env.create_tenant("acct-mail-x"),
        await http_env.create_tenant("acct-mail-y"),
    )
    tokens = await http_env.login_ok(here)
    response = await http_env.client.post(
        f"{API}/users/me/email/change",
        json={"new_email": elsewhere.email, "current_password": PASSWORD},
        headers=http_env.bearer(tokens),
    )
    assert response.status_code == 202, response.text


async def test_a_confirmation_token_works_only_for_the_account_that_requested_it(
    http_env, mail
) -> None:
    tenant = await http_env.create_tenant("acct-mail-owner")
    _, intruder_email = await add_member(http_env, tenant, "acct-mail-intruder")
    owner = await http_env.login_ok(tenant)
    intruder = await tokens_for(http_env, tenant, intruder_email)
    new_email = f"owner-{uuid.uuid4().hex[:8]}@example.com"
    await http_env.client.post(
        f"{API}/users/me/email/change",
        json={"new_email": new_email, "current_password": PASSWORD},
        headers=http_env.bearer(owner),
    )
    stolen = await http_env.client.post(
        f"{API}/users/me/email/change/confirm",
        json={"token": mail.token_for(new_email)},
        headers=http_env.bearer(intruder),
    )
    assert stolen.status_code == 422
    assert "invalid" in stolen.json()["message"]
    assert (await profile(http_env, intruder))["email"] == intruder_email
    # The owner can still use it.
    ok = await http_env.client.post(
        f"{API}/users/me/email/change/confirm",
        json={"token": mail.token_for(new_email)},
        headers=http_env.bearer(owner),
    )
    assert ok.status_code == 200, ok.text


async def test_expired_superseded_and_raced_confirmations_change_nothing(http_env, mail) -> None:
    tenant = await http_env.create_tenant("acct-mail-edge")
    _, colleague_email = await add_member(http_env, tenant, "acct-mail-edge-b")
    tokens = await http_env.login_ok(tenant)

    async def request(address):
        response = await http_env.client.post(
            f"{API}/users/me/email/change",
            json={"new_email": address, "current_password": PASSWORD},
            headers=http_env.bearer(tokens),
        )
        assert response.status_code == 202, response.text
        return mail.token_for(address)

    async def confirm(token):
        return await http_env.client.post(
            f"{API}/users/me/email/change/confirm",
            json={"token": token},
            headers=http_env.bearer(tokens),
        )

    # expired
    expired_address = f"late-{uuid.uuid4().hex[:6]}@example.com"
    expired = await request(expired_address)
    async with http_env.make_uow() as uow:
        await uow.session.execute(
            text(
                "UPDATE identity.email_change_requests SET expires_at = now() - interval '1 minute' "
                "WHERE user_id = :u AND new_email = :e"
            ),
            {"u": tenant.user.id, "e": expired_address},
        )
        await uow.commit()
    assert (await confirm(expired)).status_code == 422
    # superseded by a newer request
    first = await request(f"one-{uuid.uuid4().hex[:6]}@example.com")
    await request(f"two-{uuid.uuid4().hex[:6]}@example.com")
    assert (await confirm(first)).status_code == 422
    # the address was taken by someone else between request and confirmation
    contested = f"contested-{uuid.uuid4().hex[:6]}@example.com"
    contested_token = await request(contested)
    async with http_env.make_uow() as uow:
        await uow.session.execute(
            text("UPDATE identity.users SET email = :e WHERE email = :c AND org_id = :o"),
            {"e": contested, "c": colleague_email.lower(), "o": tenant.org_id},
        )
        await uow.commit()
    lost = await confirm(contested_token)
    assert lost.status_code == 409, lost.text
    assert (await profile(http_env, tokens))["email"] == tenant.email


# --- 4. password -------------------------------------------------------------------------------------


async def test_password_change_ends_other_logins_and_keeps_this_one(http_env) -> None:
    tenant = await http_env.create_tenant("acct-pw")
    other_device = await http_env.login_ok(tenant)
    mine = await http_env.login_ok(tenant)
    changed = await http_env.client.post(
        f"{API}/users/me/password/change",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=http_env.bearer(mine),
    )
    assert changed.status_code == 204, changed.text
    assert (await refresh(http_env, other_device)).status_code != 200
    assert (await refresh(http_env, mine)).status_code == 200
    assert (await login_as(http_env, tenant, tenant.email, NEW_PASSWORD)).status_code == 200
    assert (await login_as(http_env, tenant, tenant.email, PASSWORD)).status_code != 200
    async with http_env.make_uow() as uow:  # stored hashed (argon2), never in clear
        stored = (
            await uow.session.execute(
                text("SELECT password_hash FROM identity.users WHERE id = :u"),
                {"u": tenant.user.id},
            )
        ).scalar_one()
    assert NEW_PASSWORD not in stored and stored.startswith("$argon2")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            {"current_password": "not-my-password", "new_password": NEW_PASSWORD},
            "Current password is incorrect",
        ),
        ({"current_password": PASSWORD, "new_password": "short"}, None),
        ({"current_password": PASSWORD, "new_password": PASSWORD}, None),  # reuse
    ],
    ids=["wrong-current", "weak", "reuse"],
)
async def test_refused_password_changes_return_422_and_change_nothing(
    http_env, body, message
) -> None:
    tenant = await http_env.create_tenant("acct-pw-bad")
    tokens = await http_env.login_ok(tenant)
    response = await http_env.client.post(
        f"{API}/users/me/password/change", json=body, headers=http_env.bearer(tokens)
    )
    assert response.status_code == 422, response.text  # never 401: the session is still valid
    if message:
        assert message in response.json()["message"]
    assert (await refresh(http_env, tokens)).status_code == 200
    assert (await login_as(http_env, tenant, tenant.email, PASSWORD)).status_code == 200


async def test_current_password_guessing_is_throttled_per_user(http_env) -> None:
    tenant = await http_env.create_tenant("acct-pw-throttle")
    tokens = await http_env.login_ok(tenant)
    statuses = []
    for _ in range(11):
        response = await http_env.client.post(
            f"{API}/users/me/password/change",
            json={"current_password": "guess", "new_password": NEW_PASSWORD},
            headers=http_env.bearer(tokens),
        )
        statuses.append(response.status_code)
    assert statuses[:10] == [422] * 10
    assert statuses[10] == 403  # the 11th attempt in 15 minutes is refused before checking


# --- 5. authentication and CSRF ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/users/me/username", {"username": "nobody"}),
        (
            "POST",
            "/users/me/email/change",
            {"new_email": "x@example.com", "current_password": PASSWORD},
        ),
        ("POST", "/users/me/email/change/confirm", {"token": "x" * 43}),
        (
            "POST",
            "/users/me/password/change",
            {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        ),
    ],
)
async def test_account_changes_require_a_bearer_token_and_ignore_cookies(
    http_env, method, path, body
) -> None:
    tenant = await http_env.create_tenant("acct-anon")
    tokens = await http_env.login_ok(tenant)
    # A cross-site page could make the browser attach cookies, never an Authorization header.
    http_env.client.cookies.set("__Secure-gd_refresh", tokens["refresh_token"], path="/")
    try:
        response = await http_env.client.request(
            method,
            f"{API}{path}",
            json=body,
            headers={"X-GuildDesk-Auth": "cookie", "Origin": "https://evil.example"},
        )
    finally:
        http_env.client.cookies.clear()
    assert response.status_code == 401, response.text


async def test_cookie_mode_accepts_the_loopback_alias_and_still_refuses_foreign_origins(
    http_env,
) -> None:
    """Cookie-mode CSRF check uses the same origin list as CORS: in development the page
    may be on 127.0.0.1 instead of localhost; a foreign origin is still refused."""
    tenant = await http_env.create_tenant("acct-cookie")
    body = {"org_slug": tenant.slug, "email": tenant.email, "password": PASSWORD}
    for origin, expected in (("http://127.0.0.1:5173", 200), ("https://evil.example", 403)):
        response = await http_env.client.post(
            f"{API}/auth/login",
            json=body,
            headers={
                "X-GuildDesk-Auth": "cookie",
                "Origin": origin,
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert response.status_code == expected, (origin, response.text)
