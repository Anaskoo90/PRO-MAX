"""
OAuth2 / OpenID Connect client — a generic Authorization Code flow client
configured per external provider (config values, e.g. actual Discord OAuth2
client id/secret, are still unconfigured — this is the mechanism, not a
specific provider integration). Supports plain OAuth2 userinfo endpoints as
well as providers that return a signed OIDC id_token.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import httpx
import jwt

from app.platform_core.errors.infrastructure_exceptions import InfrastructureError
from app.platform_core.shared_kernel.constants import TIMEOUT_EXTERNAL_SECONDS


@dataclass(frozen=True, slots=True)
class OAuth2ProviderConfig:
    provider_key: str  # e.g. "discord"
    client_id: str
    client_secret: str
    authorization_endpoint: str
    token_endpoint: str
    userinfo_endpoint: str | None  # None if identity comes only from the id_token
    redirect_uri: str
    scopes: tuple[str, ...]
    jwks_uri: str | None = None  # required only if verifying an id_token
    issuer: str | None = None
    # "s256": send an RFC 7636 S256 code_challenge and the code_verifier at the exchange, in
    # addition to client authentication. Enable per provider only once a real integration
    # test has shown that the provider refuses a wrong or missing verifier.
    pkce: Literal["off", "s256"] = "off"


@dataclass(frozen=True, slots=True)
class ExternalIdentity:
    provider_key: str
    subject: str  # provider's stable user id
    email: str | None
    email_verified: bool
    display_name: str | None


class OAuth2ExchangeError(InfrastructureError):
    pass


class OAuth2Client:
    def __init__(self, config: OAuth2ProviderConfig) -> None:
        self._config = config

    @property
    def uses_pkce(self) -> bool:
        return self._config.pkce == "s256"

    def build_authorization_url(self, *, state: str, code_challenge: str | None = None) -> str:
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": self._config.client_id,
            "redirect_uri": self._config.redirect_uri,
            "scope": " ".join(self._config.scopes),
            "state": state,
        }
        if self.uses_pkce:
            if not code_challenge:
                raise ValueError("PKCE is enabled for this provider but no code_challenge given")
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{self._config.authorization_endpoint}?{httpx.QueryParams(params)}"

    async def exchange_code(self, code: str, *, code_verifier: str | None = None) -> dict[str, Any]:
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._config.redirect_uri,
            "client_id": self._config.client_id,
            "client_secret": self._config.client_secret,
        }
        if self.uses_pkce:
            if not code_verifier:
                raise ValueError("PKCE is enabled for this provider but no code_verifier was given")
            data["code_verifier"] = code_verifier
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_EXTERNAL_SECONDS) as client:
                response = await client.post(
                    self._config.token_endpoint,
                    data=data,
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise OAuth2ExchangeError(
                f"OAuth provider '{self._config.provider_key}' token endpoint is unavailable"
            ) from exc
        if response.status_code >= 400:
            raise OAuth2ExchangeError(
                f"OAuth provider '{self._config.provider_key}' rejected the code "
                f"with status {response.status_code}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise OAuth2ExchangeError("OAuth token endpoint returned invalid JSON") from exc

    async def fetch_external_identity(self, token_response: dict[str, Any]) -> ExternalIdentity:
        access_token = token_response.get("access_token")
        if self._config.userinfo_endpoint and access_token:
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT_EXTERNAL_SECONDS) as client:
                    response = await client.get(
                        self._config.userinfo_endpoint,
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise OAuth2ExchangeError(
                    f"OAuth provider '{self._config.provider_key}' userinfo request failed"
                ) from exc
            subject = payload.get("sub") or payload.get("id")
            if not subject:
                raise OAuth2ExchangeError("OAuth userinfo response is missing a subject")
            return ExternalIdentity(
                provider_key=self._config.provider_key,
                subject=str(subject),
                email=payload.get("email"),
                email_verified=bool(
                    payload.get("email_verified", payload.get("verified", False))
                ),
                display_name=payload.get("name") or payload.get("username"),
            )

        id_token = token_response.get("id_token")
        if id_token:
            claims = self._verify_id_token(id_token)
            return ExternalIdentity(
                provider_key=self._config.provider_key,
                subject=claims["sub"],
                email=claims.get("email"),
                email_verified=bool(claims.get("email_verified", False)),
                display_name=claims.get("name"),
            )

        raise OAuth2ExchangeError(
            "Provider returned neither a userinfo endpoint result nor an id_token"
        )

    def _verify_id_token(self, id_token: str) -> dict[str, Any]:
        if not self._config.jwks_uri:
            raise OAuth2ExchangeError(
                f"Provider '{self._config.provider_key}' returned an id_token but has no "
                "jwks_uri configured — refusing to decode it without signature verification"
            )
        try:
            jwk_client = jwt.PyJWKClient(self._config.jwks_uri)
            signing_key = jwk_client.get_signing_key_from_jwt(id_token)
            return jwt.decode(
                id_token,
                key=signing_key.key,
                algorithms=["RS256"],
                audience=self._config.client_id,
                issuer=self._config.issuer,
            )
        except jwt.PyJWTError as exc:
            raise OAuth2ExchangeError("OAuth id_token verification failed") from exc
