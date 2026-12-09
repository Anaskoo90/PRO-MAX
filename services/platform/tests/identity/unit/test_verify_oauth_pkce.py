"""The manual PKCE verification script (app.identity.verify_oauth_pkce), driven against a
fake token endpoint: its verdict logic, and that it never prints a secret, code or verifier.
The real check against Discord is run by hand (see the script's docstring)."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from app.identity import verify_oauth_pkce as script
from app.identity.infrastructure.oauth2_client import OAuth2ProviderConfig

SECRET = "staging-client-secret-value"


def _config() -> OAuth2ProviderConfig:
    return OAuth2ProviderConfig(
        provider_key="discord",
        client_id="cid",
        client_secret=SECRET,
        authorization_endpoint="https://provider.example/authorize",
        token_endpoint="https://provider.example/token",
        userinfo_endpoint=None,
        redirect_uri="https://app.example/cb",
        scopes=("identify",),
    )


class _Provider:
    """Token endpoint that remembers the challenge of each authorization URL it was shown."""

    def __init__(self, *, enforces: bool) -> None:
        self.enforces = enforces
        self.challenges: list[str] = []

    def code_for(self, url: str) -> str:
        self.challenges.append(parse_qs(urlparse(url).query)["code_challenge"][0])
        return f"code-{len(self.challenges)}"

    def post(self, url, *, data, headers, timeout):
        challenge = self.challenges[int(data["code"].split("-")[1]) - 1]
        verifier = data.get("code_verifier")
        ok = (
            verifier is not None
            and base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
            == challenge
        )
        if ok or not self.enforces:
            return httpx.Response(200, json={"access_token": "provider-access-token"})
        return httpx.Response(400, json={"error": "invalid_grant"})


def _run(monkeypatch, capsys, provider: _Provider) -> tuple[int, str]:
    monkeypatch.setattr(script, "discord_config", _config)
    monkeypatch.setattr(httpx, "post", provider.post)
    urls: list[str] = []
    real_print = print

    def capture(*args, **kwargs):
        if args and str(args[0]).startswith("https://provider.example/authorize"):
            urls.append(str(args[0]))
        real_print(*args, **kwargs)

    monkeypatch.setattr("builtins.print", capture)
    code = script.main(["x", "discord"], read_code=lambda: provider.code_for(urls[-1]))
    return code, capsys.readouterr().out


def test_passes_only_when_the_provider_refuses_wrong_and_missing_verifiers(
    monkeypatch, capsys
) -> None:
    code, out = _run(monkeypatch, capsys, _Provider(enforces=True))
    assert code == 0 and "PASS" in out


def test_fails_when_the_provider_ignores_the_verifier(monkeypatch, capsys) -> None:
    code, out = _run(monkeypatch, capsys, _Provider(enforces=False))
    assert code == 1 and "FAIL: do NOT enable PKCE" in out


def test_output_never_contains_secrets_codes_tokens_or_verifiers(monkeypatch, capsys) -> None:
    _code, out = _run(monkeypatch, capsys, _Provider(enforces=True))
    assert SECRET not in out
    assert "provider-access-token" not in out
    assert "code-" not in out  # the pasted authorization codes are never echoed
    assert "code_verifier" not in out


def test_refuses_to_run_without_staging_configuration(monkeypatch) -> None:
    class _Settings:
        oauth_discord_client_id = None
        oauth_discord_client_secret = None
        oauth_discord_redirect_uri = None

    monkeypatch.setattr(script, "get_settings", lambda: _Settings())
    with pytest.raises(SystemExit):
        script.discord_config()
