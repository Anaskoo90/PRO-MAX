"""Verify, against the real provider, that it enforces PKCE (S256) before PKCE is switched on.

    python -m app.identity.verify_oauth_pkce discord

Run it by hand, from a machine that can reach the provider, with a STAGING OAuth application
(never production): the same OAUTH_DISCORD_CLIENT_ID / _CLIENT_SECRET / _REDIRECT_URI
settings the API uses, read from the environment. Nothing is written anywhere.

Three rounds, each with a fresh authorization (a provider may void a code after one failed
exchange). For each round the script prints an authorization URL; open it, sign in with a
test account, and paste the ``code`` parameter of the URL you are redirected to. The redirect
target does not need to serve anything: copy the code from the address bar.

1. the exchange sends a WRONG code_verifier          -> must be refused
2. the exchange sends NO code_verifier               -> must be refused
3. the exchange sends the right code_verifier        -> must succeed

Enable PKCE for the provider (OAUTH_DISCORD_PKCE=s256) only if the script ends with
"PASS". Its output never contains a token, a code, a verifier or the client secret: only the
round, the HTTP status and the provider's OAuth error code. Record the result and date in the
runbook.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import sys
from dataclasses import dataclass

import httpx

from app.identity.infrastructure.oauth2_client import OAuth2ProviderConfig
from app.platform_core.configuration.settings import get_settings

_ROUNDS = (
    ("wrong verifier", "wrong", False),
    ("missing verifier", "missing", False),
    ("correct verifier", "correct", True),
)


@dataclass(frozen=True)
class RoundResult:
    name: str
    expected_success: bool
    status_code: int
    oauth_error: str | None

    @property
    def passed(self) -> bool:
        succeeded = self.status_code == 200
        return succeeded == self.expected_success


def _verifier() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(config: OAuth2ProviderConfig, *, challenge: str) -> str:
    params = httpx.QueryParams(
        {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "scope": " ".join(config.scopes),
            "state": secrets.token_urlsafe(16),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{config.authorization_endpoint}?{params}"


def exchange(config: OAuth2ProviderConfig, *, code: str, verifier: str | None) -> RoundResult:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.redirect_uri,
        "client_id": config.client_id,
        "client_secret": config.client_secret,
    }
    if verifier is not None:
        data["code_verifier"] = verifier
    response = httpx.post(
        config.token_endpoint, data=data, headers={"Accept": "application/json"}, timeout=15
    )
    try:
        error = response.json().get("error") if response.status_code != 200 else None
    except ValueError:
        error = "non-json response"
    return RoundResult(
        name="", expected_success=False, status_code=response.status_code, oauth_error=error
    )


def run_round(
    config: OAuth2ProviderConfig, *, name: str, mode: str, expected_success: bool, read_code
) -> RoundResult:
    verifier = _verifier()
    print(
        f"\n[{name}] open this URL, sign in with a TEST account, "
        "then paste the `code` from the redirect:"
    )
    print(authorization_url(config, challenge=_challenge(verifier)))
    code = read_code().strip()
    sent = {"wrong": _verifier(), "missing": None, "correct": verifier}[mode]
    result = exchange(config, code=code, verifier=sent)
    return RoundResult(
        name=name,
        expected_success=expected_success,
        status_code=result.status_code,
        oauth_error=result.oauth_error,
    )


def discord_config() -> OAuth2ProviderConfig:
    settings = get_settings()
    if not (
        settings.oauth_discord_client_id
        and settings.oauth_discord_client_secret
        and settings.oauth_discord_redirect_uri
    ):
        raise SystemExit(
            "OAUTH_DISCORD_CLIENT_ID, _CLIENT_SECRET and _REDIRECT_URI must be set (staging app)"
        )
    return OAuth2ProviderConfig(
        provider_key="discord",
        client_id=settings.oauth_discord_client_id,
        client_secret=settings.oauth_discord_client_secret.get_secret_value(),
        authorization_endpoint="https://discord.com/oauth2/authorize",
        token_endpoint="https://discord.com/api/oauth2/token",
        userinfo_endpoint="https://discord.com/api/users/@me",
        redirect_uri=str(settings.oauth_discord_redirect_uri),
        scopes=("identify", "email"),
    )


def main(argv: list[str], read_code=input) -> int:
    if argv[1:] != ["discord"]:
        print("usage: python -m app.identity.verify_oauth_pkce discord", file=sys.stderr)
        return 2
    config = discord_config()
    results = [
        run_round(config, name=name, mode=mode, expected_success=expected, read_code=read_code)
        for name, mode, expected in _ROUNDS
    ]
    print()
    for result in results:
        expectation = "accepted" if result.expected_success else "refused"
        verdict = "ok" if result.passed else "UNEXPECTED"
        print(
            f"{result.name:18} expected {expectation:8} -> "
            f"HTTP {result.status_code} {result.oauth_error or ''} [{verdict}]"
        )
    passed = all(result.passed for result in results)
    print(
        "\nPASS: the provider enforces S256 PKCE"
        if passed
        else "\nFAIL: do NOT enable PKCE for this provider"
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
