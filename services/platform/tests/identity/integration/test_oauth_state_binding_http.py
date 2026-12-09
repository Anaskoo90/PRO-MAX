"""M3: the OAuth ``state`` is bound to the client that started the authorization flow.

Real app, real PostgreSQL + Redis, real OAuth2LoginService and AuthenticationService; only
the provider (code exchange + userinfo) is faked. A state on its own is no longer enough to
finish a login: the callback must also present the binding nonce created with it - from the
HttpOnly ``gd_oauth`` cookie in cookie mode, or the ``binding`` field for API clients.
Without it, an attacker who starts a flow in their own browser and gets a victim to finish
it (login CSRF / session fixation into the attacker's account) is refused.
"""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from datetime import timedelta
from http.cookies import SimpleCookie
from unittest import mock

import httpx
import pytest
from app.identity.application.authentication import OAuth2LoginService
from app.identity.presentation import deps
from app.main import app, identity_module
from app.platform_core.messaging.idempotency import RedisIdempotencyStore
from app.platform_core.security.token import JwtTokenService

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

WEB_ORIGIN = "http://localhost:5173"
BROWSER = {"X-GuildDesk-Auth": "cookie", "Origin": WEB_ORIGIN, "Sec-Fetch-Site": "same-site"}
OAUTH_COOKIE = "__Secure-gd_oauth"


@dataclass(frozen=True)
class _Identity:
    email: str
    provider_key: str = "discord"
    subject: str = "provider-user-1"
    email_verified: bool = True
    display_name: str | None = "Member"


class _Provider:
    def __init__(self, email: str) -> None:
        self.email = email
        self.exchanges = 0

    uses_pkce = False

    def build_authorization_url(self, *, state: str, code_challenge: str | None = None) -> str:
        return f"https://provider.example/authorize?state={state}"

    async def exchange_code(self, code: str, *, code_verifier: str | None = None) -> dict:
        self.exchanges += 1
        return {"access_token": f"at-{code}"}

    async def fetch_external_identity(self, token_response: dict) -> _Identity:
        return _Identity(email=self.email)


def _install(email: str, *, token_service: JwtTokenService | None = None) -> _Provider:
    provider = _Provider(email)
    service = OAuth2LoginService(
        uow_factory=identity_module._uow_factory,
        oauth2_clients={"discord": provider},
        authentication_service=identity_module.authentication_service,
        token_service=token_service or identity_module.token_service,
        state_replay_store=RedisIdempotencyStore(identity_module.redis_client),
    )
    app.dependency_overrides[deps.get_oauth2_login_service] = lambda: service
    return provider


def _client() -> httpx.AsyncClient:
    ip = f"10.{random.randint(1, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 5555)), base_url="https://api.test")


async def _authorize(client, tenant, headers=None):
    response = await client.get(
        f"{API}/auth/oauth2/discord/authorize", params={"org_id": str(tenant.org_id)}, headers=headers or {}
    )
    assert response.status_code == 200, response.text
    return response


async def _callback(client, state, *, binding=None, headers=None):
    body = {"code": "provider-code", "state": state}
    if binding is not None:
        body["binding"] = binding
    return await client.post(f"{API}/auth/oauth2/discord/callback", json=body, headers=headers or {})


def _cookie(response) -> SimpleCookie:
    jar = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        jar.load(header)
    return jar


# --- browsers (cookie mode) ---------------------------------------------------------------------


async def test_the_browser_that_started_the_flow_can_finish_it(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-same")
    provider = _install(tenant.email)
    async with _client() as browser:
        started = await _authorize(browser, tenant, BROWSER)
        data = started.json()["data"]
        assert data["binding"] is None  # the nonce never reaches script in cookie mode
        morsel = _cookie(started)[OAUTH_COOKIE]
        assert morsel["httponly"] and morsel["secure"]
        assert morsel["samesite"].lower() == "lax"
        assert morsel["path"] == "/api/v1/auth/oauth2"
        assert 0 < int(morsel["max-age"]) <= 600
        assert morsel.value not in started.text

        finished = await _callback(browser, data["state"], headers=BROWSER)
        assert finished.status_code == 200, finished.text
        assert finished.json()["data"]["access_token"]
        assert _cookie(finished)[OAUTH_COOKIE]["max-age"] == "0"  # nonce cleared after use
    assert provider.exchanges == 1


async def test_a_state_started_in_another_browser_is_refused(http_env) -> None:
    """Login CSRF: the attacker starts the flow, the victim's browser finishes it."""
    tenant = await http_env.create_tenant("oauth-cross")
    provider = _install(tenant.email)
    async with _client() as attacker, _client() as victim:
        state = (await _authorize(attacker, tenant, BROWSER)).json()["data"]["state"]
        await _authorize(victim, tenant, BROWSER)  # the victim has a nonce of its own
        refused = await _callback(victim, state, headers=BROWSER)
    assert refused.status_code == 422, refused.text
    assert provider.exchanges == 0  # the provider code is never redeemed


async def test_a_callback_without_the_nonce_cookie_is_refused(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-missing")
    provider = _install(tenant.email)
    async with _client() as started_here, _client() as fresh:
        state = (await _authorize(started_here, tenant, BROWSER)).json()["data"]["state"]
        refused = await _callback(fresh, state, headers=BROWSER)
    assert refused.status_code == 422
    assert provider.exchanges == 0


async def test_a_body_binding_cannot_replace_the_cookie_in_cookie_mode(http_env) -> None:
    """The attacker knows its own binding (API mode) and posts it from the victim's browser."""
    tenant = await http_env.create_tenant("oauth-body")
    provider = _install(tenant.email)
    async with _client() as attacker, _client() as victim:
        data = (await _authorize(attacker, tenant)).json()["data"]  # API mode: binding in body
        await _authorize(victim, tenant, BROWSER)
        refused = await _callback(victim, data["state"], binding=data["binding"], headers=BROWSER)
    assert refused.status_code == 422
    assert provider.exchanges == 0


async def test_a_refused_attempt_does_not_burn_the_rightful_browsers_state(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-burn")
    _install(tenant.email)
    async with _client() as owner, _client() as other:
        state = (await _authorize(owner, tenant, BROWSER)).json()["data"]["state"]
        assert (await _callback(other, state, headers=BROWSER)).status_code == 422
        assert (await _callback(owner, state, headers=BROWSER)).status_code == 200


async def test_a_state_is_single_use(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-replay")
    provider = _install(tenant.email)
    async with _client() as browser:
        started = await _authorize(browser, tenant, BROWSER)
        state = started.json()["data"]["state"]
        nonce = _cookie(started)[OAUTH_COOKIE].value
        assert (await _callback(browser, state, headers=BROWSER)).status_code == 200
        browser.cookies.set(OAUTH_COOKIE, nonce, domain="api.test", path="/api/v1/auth/oauth2")
        replay = await _callback(browser, state, headers=BROWSER)
    assert replay.status_code == 422
    assert provider.exchanges == 1


async def test_an_expired_state_is_refused(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-expired")
    short = JwtTokenService(signing_key=identity_module.token_service._signing_key)
    original = short.issue_oauth_state_token

    def expired(**kwargs):
        return original(**{**kwargs, "ttl": timedelta(seconds=-5)})

    provider = _install(tenant.email, token_service=short)
    with mock.patch.object(short, "issue_oauth_state_token", side_effect=expired):
        async with _client() as browser:
            state = (await _authorize(browser, tenant, BROWSER)).json()["data"]["state"]
            refused = await _callback(browser, state, headers=BROWSER)
    assert refused.status_code == 422
    assert provider.exchanges == 0


async def test_a_state_for_another_provider_is_refused(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-provider")
    provider = _install(tenant.email)
    service = app.dependency_overrides[deps.get_oauth2_login_service]()
    service._oauth2_clients["other"] = provider
    async with _client() as browser:
        state = (await _authorize(browser, tenant, BROWSER)).json()["data"]["state"]
        refused = await browser.post(
            f"{API}/auth/oauth2/other/callback", json={"code": "c", "state": state}, headers=BROWSER
        )
    assert refused.status_code == 422
    assert provider.exchanges == 0


async def test_a_cross_site_callback_is_refused_before_anything_is_read(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-csrf")
    provider = _install(tenant.email)
    async with _client() as browser:
        state = (await _authorize(browser, tenant, BROWSER)).json()["data"]["state"]
        hostile = {**BROWSER, "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
        refused = await _callback(browser, state, headers=hostile)
    assert refused.status_code == 403
    assert provider.exchanges == 0


# --- API clients (JSON body) --------------------------------------------------------------------


async def test_an_api_client_finishes_with_the_binding_it_was_given(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-api")
    _install(tenant.email)
    async with _client() as client:
        started = await _authorize(client, tenant)
        assert OAUTH_COOKIE not in _cookie(started)  # no cookie outside cookie mode
        data = started.json()["data"]
        assert data["binding"] and data["binding"] not in data["state"]
        finished = await _callback(client, data["state"], binding=data["binding"])
    assert finished.status_code == 200, finished.text
    assert finished.json()["data"]["refresh_token"]


@pytest.mark.parametrize("binding", [None, "", "wrong-binding-value-wrong-binding-value-xx"])
async def test_an_api_callback_without_the_right_binding_is_refused(http_env, binding) -> None:
    tenant = await http_env.create_tenant("oauth-api-bad")
    provider = _install(tenant.email)
    async with _client() as client:
        state = (await _authorize(client, tenant)).json()["data"]["state"]
        refused = await _callback(client, state, binding=binding)
    assert refused.status_code == 422
    assert provider.exchanges == 0


async def test_refusals_do_not_wait_on_the_provider(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-fast")
    _install(tenant.email)
    async with _client() as a, _client() as b:
        state = (await _authorize(a, tenant, BROWSER)).json()["data"]["state"]
        started = time.monotonic()
        assert (await _callback(b, state, headers=BROWSER)).status_code == 422
    assert time.monotonic() - started < 2


# --- PKCE (implemented, off by default) ---------------------------------------------------------


class _PkceProvider(_Provider):
    """Behaves like a provider that enforces S256: it remembers the challenge sent with the
    authorization and refuses an exchange whose verifier does not hash to it."""

    uses_pkce = True

    def __init__(self, email: str) -> None:
        super().__init__(email)
        self.challenge: str | None = None
        self.verifiers: list[str | None] = []

    def build_authorization_url(self, *, state: str, code_challenge: str | None = None) -> str:
        self.challenge = code_challenge
        return f"https://provider.example/authorize?state={state}&code_challenge={code_challenge}"

    async def exchange_code(self, code: str, *, code_verifier: str | None = None) -> dict:
        self.verifiers.append(code_verifier)
        if code_verifier is None or JwtTokenService.pkce_s256_challenge(code_verifier) != self.challenge:
            from app.identity.infrastructure.oauth2_client import OAuth2ExchangeError

            raise OAuth2ExchangeError("invalid_grant")
        return await super().exchange_code(code)


def _install_pkce(email: str) -> _PkceProvider:
    provider = _PkceProvider(email)
    service = OAuth2LoginService(
        uow_factory=identity_module._uow_factory,
        oauth2_clients={"discord": provider},
        authentication_service=identity_module.authentication_service,
        token_service=identity_module.token_service,
        state_replay_store=RedisIdempotencyStore(identity_module.redis_client),
    )
    app.dependency_overrides[deps.get_oauth2_login_service] = lambda: service
    return provider


async def test_with_pkce_the_verifier_sent_at_the_callback_matches_the_challenge(http_env) -> None:
    tenant = await http_env.create_tenant("oauth-pkce")
    provider = _install_pkce(tenant.email)
    async with _client() as browser:
        started = (await _authorize(browser, tenant, BROWSER)).json()["data"]
        assert provider.challenge and provider.challenge in started["authorization_url"]
        finished = await _callback(browser, started["state"], headers=BROWSER)

    assert finished.status_code == 200, finished.text
    [verifier] = provider.verifiers
    assert len(verifier) == 43 and verifier not in finished.text and verifier not in started["authorization_url"]


async def test_with_pkce_a_code_from_another_flow_is_refused_by_the_provider(http_env) -> None:
    """The verifier is per flow: finishing flow B with the challenge of flow A fails."""
    tenant = await http_env.create_tenant("oauth-pkce-swap")
    provider = _install_pkce(tenant.email)
    async with _client() as browser:
        await _authorize(browser, tenant, BROWSER)
        first_challenge = provider.challenge
        second = (await _authorize(browser, tenant, BROWSER)).json()["data"]
        provider.challenge = first_challenge  # the provider issued this code for flow A
        refused = await _callback(browser, second["state"], headers=BROWSER)

    assert refused.status_code == 503  # OAuth2ExchangeError: the provider refused the code
    assert JwtTokenService.pkce_s256_challenge(provider.verifiers[0]) != first_challenge


def test_pkce_is_off_by_default_for_discord() -> None:
    from app.platform_core.configuration.settings import PlatformSettings

    assert PlatformSettings.model_fields["oauth_discord_pkce"].default == "off"
