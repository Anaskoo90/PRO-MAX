from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from app.identity.infrastructure.oauth2_client import (
    OAuth2Client,
    OAuth2ExchangeError,
    OAuth2ProviderConfig,
)


def _config(**overrides) -> OAuth2ProviderConfig:
    return OAuth2ProviderConfig(
        provider_key="discord",
        client_id="client-id",
        client_secret="client-secret",
        authorization_endpoint="https://discord.com/oauth2/authorize",
        token_endpoint="https://discord.com/api/oauth2/token",
        userinfo_endpoint="https://discord.com/api/users/@me",
        redirect_uri="https://app.example.com/oauth/callback",
        scopes=("identify", "email"),
        **overrides,
    )


def test_authorization_url_uses_caller_supplied_state_and_required_parameters() -> None:
    url = OAuth2Client(_config()).build_authorization_url(state="signed-state")
    query = parse_qs(urlparse(url).query)

    assert query["state"] == ["signed-state"]
    assert query["client_id"] == ["client-id"]
    assert query["response_type"] == ["code"]
    assert query["scope"] == ["identify email"]


class _Response:
    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {
            "id": "discord-user-123",
            "email": "member@example.com",
            "verified": True,
            "username": "Member",
        }


class _HttpClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None

    async def get(self, url: str, *, headers: dict[str, str]) -> _Response:
        assert headers == {"Authorization": "Bearer provider-access-token"}
        return _Response()


@pytest.mark.asyncio
async def test_userinfo_maps_discord_verified_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _HttpClient())

    identity = await OAuth2Client(_config()).fetch_external_identity(
        {"access_token": "provider-access-token"}
    )

    assert identity.subject == "discord-user-123"
    assert identity.email == "member@example.com"
    assert identity.email_verified is True
    assert identity.display_name == "Member"


class _FailingHttpClient(_HttpClient):
    async def get(self, url: str, *, headers: dict[str, str]) -> _Response:
        raise httpx.ConnectError("provider unavailable")


@pytest.mark.asyncio
async def test_userinfo_transport_failure_is_mapped_to_dependency_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _FailingHttpClient())

    with pytest.raises(OAuth2ExchangeError):
        await OAuth2Client(_config()).fetch_external_identity(
            {"access_token": "provider-access-token"}
        )


# --- PKCE (off by default; see docs/api/oauth-flow-binding.md) -------------------------------


class _TokenEndpoint(_HttpClient):
    def __init__(self) -> None:
        self.posted: dict | None = None

    async def post(self, url: str, *, data: dict, headers: dict) -> _Response:
        self.posted = data
        return _Response()


def test_pkce_is_off_unless_configured() -> None:
    client = OAuth2Client(_config())
    url = client.build_authorization_url(state="s", code_challenge="ignored")
    query = parse_qs(urlparse(url).query)

    assert client.uses_pkce is False
    assert "code_challenge" not in query and "code_challenge_method" not in query


@pytest.mark.asyncio
async def test_without_pkce_the_exchange_sends_no_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    endpoint = _TokenEndpoint()
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: endpoint)

    await OAuth2Client(_config()).exchange_code("code", code_verifier="ignored")

    assert "code_verifier" not in endpoint.posted
    assert endpoint.posted["client_secret"] == "client-secret"


def test_with_pkce_the_authorization_url_carries_an_s256_challenge() -> None:
    client = OAuth2Client(_config(pkce="s256"))
    url = client.build_authorization_url(state="s", code_challenge="the-challenge")
    query = parse_qs(urlparse(url).query)

    assert query["code_challenge"] == ["the-challenge"]
    assert query["code_challenge_method"] == ["S256"]


@pytest.mark.asyncio
async def test_with_pkce_the_exchange_sends_the_verifier_and_still_authenticates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = _TokenEndpoint()
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: endpoint)

    await OAuth2Client(_config(pkce="s256")).exchange_code("code", code_verifier="v" * 43)

    assert endpoint.posted["code_verifier"] == "v" * 43
    assert endpoint.posted["client_secret"] == "client-secret"


@pytest.mark.asyncio
async def test_with_pkce_a_missing_challenge_or_verifier_is_a_bug_not_a_silent_downgrade() -> None:
    client = OAuth2Client(_config(pkce="s256"))
    with pytest.raises(ValueError):
        client.build_authorization_url(state="s")
    with pytest.raises(ValueError):
        await client.exchange_code("code")
