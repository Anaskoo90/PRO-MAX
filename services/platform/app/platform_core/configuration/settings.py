"""
Base application settings, environment-driven via pydantic-settings.

Bounded contexts extend PlatformSettings (not replace it) for
context-specific config, e.g.:

    class BillingSettings(PlatformSettings):
        stripe_api_key: str

so every context inherits the same env-loading, validation, and profile
semantics rather than reimplementing config loading per context.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import (
    AnyHttpUrl,
    Field,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import ENV_FILE_SENTINEL

from app.platform_core.configuration.connection_security import production_connection_problems
from app.platform_core.configuration.profiles import EnvironmentProfile
from app.platform_core.configuration.secret_strength import (
    generated_secret_problems,
    key_bytes_problems,
    provided_secret_problems,
)

# The platform package root (services/platform/, where .env actually lives,
# alongside pyproject.toml and alembic/) — four levels up from this file:
# configuration/ -> platform_core/ -> app/ -> services/platform/.
# Resolved from this file's own location rather than a bare ".env", which
# pydantic-settings would otherwise resolve against the process's current
# working directory at import time — meaning it only worked when uvicorn
# happened to be launched from inside services/platform.
_PLATFORM_ROOT = Path(__file__).resolve().parents[3]
_ENV_FILE = _PLATFORM_ROOT / ".env"

_TRUSTED_PROXY_MIN_PREFIX = {4: 16, 6: 48}
_TRUSTED_PROXY_PRODUCTION_MIN_PREFIX = {4: 24, 6: 64}
_IPV4_MAPPED = ipaddress.IPv6Network("::ffff:0:0/96")

# Field-encryption keys that must never protect real data, identified by the SHA-256 of
# their DECODED 32 key bytes - the bytes Fernet actually uses - never by their text: one key
# has several base64 spellings (review finding F1), so a text comparison could be bypassed.
# Fingerprints only, so no value is (re)introduced into the tree.
#
# - the documented development key, published in .env.example, docker-compose and CI;
_DEVELOPMENT_FIELD_ENCRYPTION_KEY_SHA256 = frozenset(
    {"84e0c0eafaa95a34c293f278ac52e45ce537bab5e752a00e6959a13ae103b65a"}
)
# - the dummy test value flagged by GitGuardian incident 42871909
#   (docs/security/gitguardian-incident-42871909.md).
_KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256 = frozenset(
    {"fd333ce2ab597292eb191c37f59910119d58d213a06e68d07820dafc3a50a640"}
)


def _decode_field_encryption_key(value: str) -> bytes:
    """The 32 key bytes of a Fernet key written in canonical base64, or ValueError.

    Canonical means the text is exactly what encoding its bytes produces, in the URL-safe
    alphabet Fernet generates or the standard one (Fernet accepts both): correct padding, no
    whitespace, no mixed alphabets and - the case review finding F1 found - no non-zero
    unused bits in the last character, which a lenient decoder silently drops so that four
    different texts decode to the same key. Every accepted key therefore has exactly one
    spelling per alphabet. Error messages never contain the value.
    """
    try:
        decoded = base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise ValueError("field encryption key must be a URL-safe base64 Fernet key") from exc
    if len(decoded) != 32:
        raise ValueError("field encryption key must decode to exactly 32 bytes")
    canonical = (
        base64.urlsafe_b64encode(decoded).decode("ascii"),
        base64.b64encode(decoded).decode("ascii"),
    )
    if not any(hmac.compare_digest(value, spelling) for spelling in canonical):
        raise ValueError(
            "field encryption key must be canonical base64 (as Fernet.generate_key() "
            "writes it): re-encode the same key bytes; do not generate a new key"
        )
    return decoded


def _refuse_conflicting_environment_variables(env_file: object) -> None:
    """Settings read ENVIRONMENT case-insensitively, so ENVIRONMENT=production and
    environment=local can both be present, in the process environment or in one .env file,
    and one silently wins - which could start a production process as "local" with every
    staging/production check skipped (found while reviewing F4). Conflicting spellings within
    one source are refused. A process variable overriding the .env file stays allowed: that
    is the normal way to override a file. Values are never echoed."""
    sources: list[dict[str, str | None]] = [dict(os.environ)]
    files = env_file if isinstance(env_file, list | tuple) else [env_file]
    for path in files:
        if path is not None and Path(path).is_file():
            sources.append(dotenv_values(path))
    for variables in sources:
        values = {value for name, value in variables.items() if name.lower() == "environment"}
        if len(values) > 1:
            raise ValueError(
                "ENVIRONMENT is set more than once (in different letter cases) with "
                "different values; set it exactly once"
            )


def _key_fingerprint_in(decoded: bytes, fingerprints: frozenset[str]) -> bool:
    fingerprint = hashlib.sha256(decoded).hexdigest()
    # Every entry is compared (no early exit), each in constant time.
    matches = [hmac.compare_digest(fingerprint, known) for known in fingerprints]
    return any(matches)


class PlatformSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # Validation errors must never echo configuration values: by default pydantic includes
        # the rejected input (e.g. a malformed encryption key) in the message, which ends up
        # in startup logs.
        hide_input_in_errors=True,
    )

    # Required, no default (review finding F4): every staging/production check below depends on
    # it, so a deployment that forgot to set it must not start as "local" with them skipped.
    environment: EnvironmentProfile
    service_name: str = "guilddesk-platform"

    database_url: PostgresDsn
    # Every module keeps its own connection pool (about ten of them in one process), so the
    # process can hold up to modules x (pool size + overflow) connections. The defaults are
    # SQLAlchemy's (5 + 10); lower them when PostgreSQL's max_connections is close (the pilot does).
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    redis_url: RedisDsn
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672/"
    rabbitmq_exchange: str = "guilddesk.events"
    rabbitmq_connection_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    outbox_relay_interval_seconds: float = Field(default=1.0, gt=0, le=300)
    outbox_relay_batch_size: int = Field(default=100, ge=1, le=1000)

    api_version: str = "v1"
    # Interactive API documentation (/docs, /redoc, /openapi.json). Unset = on in
    # local/development/test, off in staging/production. Setting it to true in
    # staging/production publishes the full API surface: do so only behind access control.
    api_docs_enabled: bool | None = None
    cors_allowed_origins: list[str] = Field(default_factory=list)
    # Reverse proxies / load balancers allowed to set X-Forwarded-For (CIDRs or
    # addresses). Empty = trust no proxy: the TCP peer address is the client IP.
    # See app/platform_core/api/client_ip.py.
    trusted_proxy_cidrs: list[str] = Field(default_factory=list)
    # Staging/production refuse trusted networks broader than /24 (IPv4) or /64 (IPv6)
    # unless this is set: only for proxies whose addresses genuinely change within a
    # network that no client can originate from.
    trusted_proxy_allow_broad_networks: bool = False
    # Browser sessions (refresh token in an HttpOnly cookie): see
    # app/identity/presentation/browser_session.py. Secure is required in staging/production.
    auth_cookie_secure: bool = True
    auth_cookie_samesite: Literal["strict", "lax"] = "strict"
    # Expired-session cleanup (identity.sessions). A login (token family) is deleted only
    # once it has no live session AND it is past its absolute lifetime plus this retention.
    session_cleanup_enabled: bool = True
    session_cleanup_interval_seconds: int = Field(default=3600, ge=60)
    session_cleanup_batch_size: int = Field(default=500, ge=1, le=10_000)
    session_cleanup_max_batches_per_run: int = Field(default=200, ge=1)
    session_cleanup_retention_days: int = Field(default=30, ge=1)
    web_app_base_url: AnyHttpUrl = "http://localhost:5173"
    jwt_signing_key: SecretStr = Field(
        min_length=32,
        validation_alias="GUILDDESK_SECRET_JWT_SIGNING_KEY",
    )
    token_hash_pepper: SecretStr = Field(
        min_length=32,
        validation_alias="GUILDDESK_SECRET_TOKEN_HASH_PEPPER",
    )
    field_encryption_key: SecretStr = Field(
        min_length=44,
        max_length=44,
        validation_alias="GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY",
    )

    smtp_host: str | None = None
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from_address: str = "no-reply@guilddesk.local"
    smtp_from_name: str = "GuildDesk"
    smtp_use_ssl: bool = False
    smtp_start_tls: bool = False
    smtp_timeout_seconds: float = Field(default=10.0, gt=0)

    oauth_discord_client_id: str | None = None
    oauth_discord_client_secret: SecretStr | None = None
    oauth_discord_redirect_uri: AnyHttpUrl | None = None
    # PKCE (S256) for Discord. Off until a real integration test against Discord shows that a
    # wrong code_verifier is refused (see docs/api/oauth-flow-binding.md).
    oauth_discord_pkce: Literal["off", "s256"] = "off"

    storage_backend: Literal["local", "s3"] = "local"
    local_storage_path: Path = Path("./.local-storage")
    s3_endpoint_url: AnyHttpUrl | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str | None = None
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None

    ai_provider: Literal["disabled", "openai", "anthropic"] = "disabled"
    ai_fallback_provider: Literal["openai", "anthropic"] | None = None
    ai_openai_api_key: SecretStr | None = None
    ai_openai_base_url: AnyHttpUrl = "https://api.openai.com/v1"
    ai_openai_model: str = "gpt-4o-mini"
    ai_openai_embedding_model: str = "text-embedding-3-small"
    ai_openai_embedding_dimensions: int = Field(default=1536, gt=0)
    ai_anthropic_api_key: SecretStr | None = None
    ai_anthropic_base_url: AnyHttpUrl = "https://api.anthropic.com/v1"
    ai_anthropic_model: str = "claude-3-5-haiku-latest"
    ai_anthropic_version: str = "2023-06-01"
    ai_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    ai_max_output_tokens: int = Field(default=4096, ge=1, le=32768)
    ai_requests_per_minute: int = Field(default=20, ge=1, le=1000)
    ai_max_prompt_characters: int = Field(default=50000, ge=1000, le=1000000)

    otel_exporter_endpoint: str | None = None

    @field_validator(
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "oauth_discord_client_id",
        "oauth_discord_client_secret",
        "oauth_discord_redirect_uri",
        "s3_endpoint_url",
        "s3_bucket",
        "s3_access_key",
        "s3_secret_key",
        "ai_fallback_provider",
        "ai_openai_api_key",
        "ai_anthropic_api_key",
        mode="before",
    )
    @classmethod
    def _empty_smtp_values_are_unset(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def _trusted_proxy_cidrs_must_be_valid_networks(cls, value: list[str]) -> list[str]:
        """Every entry must name actual proxy addresses: a host inside a trusted network can
        set X-Forwarded-For to any address it likes (review findings C4/C7)."""
        for cidr in value:
            try:
                # strict: "10.0.0.5/8" is refused instead of silently trusting 10.0.0.0/8.
                network = ipaddress.ip_network(cidr.strip(), strict=True)
            except ValueError as exc:
                raise ValueError(
                    f"trusted_proxy_cidrs contains an invalid network: {cidr!r} "
                    "(a host address, or a network address without host bits)"
                ) from exc
            if isinstance(network, ipaddress.IPv6Network) and network.network_address.scope_id:
                # The zone ("%eth0") is ignored when addresses are compared, so the entry would
                # trust that address on every interface: refuse it instead (review L2).
                raise ValueError(
                    f"trusted_proxy_cidrs: {cidr!r} has an IPv6 zone index; list the "
                    "address without it"
                )
            if isinstance(network, ipaddress.IPv6Network) and network.subnet_of(_IPV4_MAPPED):
                raise ValueError(
                    f"trusted_proxy_cidrs: write {cidr!r} as an IPv4 address or network"
                )
            if network.is_multicast or network.network_address.is_unspecified:
                raise ValueError(f"trusted_proxy_cidrs: {cidr!r} cannot be a proxy address")
            floor = _TRUSTED_PROXY_MIN_PREFIX[network.version]
            if network.prefixlen < floor:
                raise ValueError(
                    f"trusted_proxy_cidrs: {cidr!r} is broader than /{floor}; list the "
                    "proxies' own addresses, never a whole network clients can reach"
                )
        return value

    @field_validator("field_encryption_key")
    @classmethod
    def _field_encryption_key_must_be_fernet_compatible(cls, value: SecretStr) -> SecretStr:
        _decode_field_encryption_key(value.get_secret_value())  # raises; never echoes the value
        return value

    def __init__(self, **values: Any) -> None:
        env_file = values.get("_env_file", ENV_FILE_SENTINEL)
        if env_file is ENV_FILE_SENTINEL:
            env_file = type(self).model_config.get("env_file")
        _refuse_conflicting_environment_variables(env_file)  # before any source is read
        super().__init__(**values)

    @model_validator(mode="after")
    def _validate_production_constraints(self) -> PlatformSettings:
        """Configuration Validation: fail fast at startup, not at first request."""
        if self.smtp_use_ssl and self.smtp_start_tls:
            raise ValueError("smtp_use_ssl and smtp_start_tls cannot both be enabled")
        if (self.smtp_username is None) != (self.smtp_password is None):
            raise ValueError("smtp_username and smtp_password must be configured together")
        discord_oauth_values = (
            self.oauth_discord_client_id,
            self.oauth_discord_client_secret,
            self.oauth_discord_redirect_uri,
        )
        if any(value is not None for value in discord_oauth_values) and not all(
            value is not None for value in discord_oauth_values
        ):
            raise ValueError(
                "oauth_discord_client_id, oauth_discord_client_secret, and "
                "oauth_discord_redirect_uri must be configured together"
            )
        if (self.s3_access_key is None) != (self.s3_secret_key is None):
            raise ValueError("s3_access_key and s3_secret_key must be configured together")
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("s3_bucket must be configured when storage_backend is 's3'")
        configured_ai_keys = {
            "openai": self.ai_openai_api_key,
            "anthropic": self.ai_anthropic_api_key,
        }
        if self.ai_provider != "disabled" and configured_ai_keys[self.ai_provider] is None:
            raise ValueError(
                f"ai_{self.ai_provider}_api_key must be configured when "
                f"ai_provider is '{self.ai_provider}'"
            )
        if self.ai_provider == "disabled" and self.ai_fallback_provider is not None:
            raise ValueError("ai_fallback_provider requires an enabled ai_provider")
        if self.ai_fallback_provider == self.ai_provider:
            raise ValueError("ai_fallback_provider must differ from ai_provider")
        if (
            self.ai_fallback_provider is not None
            and configured_ai_keys[self.ai_fallback_provider] is None
        ):
            raise ValueError(
                f"ai_{self.ai_fallback_provider}_api_key must be configured when "
                "that provider is selected as fallback"
            )
        if self.environment.is_production_like and not self.cors_allowed_origins:
            raise ValueError(
                "cors_allowed_origins must be explicitly set in staging/production"
            )
        if self.environment.is_production_like and not self.smtp_host:
            raise ValueError("smtp_host must be configured in staging/production")
        if self.environment.is_production_like and self.storage_backend != "s3":
            raise ValueError("storage_backend must be 's3' in staging/production")
        if self.environment.is_production_like and not self.trusted_proxy_allow_broad_networks:
            for cidr in self.trusted_proxy_cidrs:
                network = ipaddress.ip_network(cidr.strip(), strict=True)
                floor = _TRUSTED_PROXY_PRODUCTION_MIN_PREFIX[network.version]
                if network.prefixlen < floor:
                    raise ValueError(
                        f"trusted_proxy_cidrs: {cidr!r} is broader than /{floor} in "
                        "staging/production; list the proxies' own addresses, or set "
                        "trusted_proxy_allow_broad_networks if no client can reach the API "
                        "from inside that network"
                    )
        if any(origin.strip() == "*" for origin in self.cors_allowed_origins):
            # CORS runs with credentials (the HttpOnly refresh cookie): a wildcard would let
            # every site make credentialed requests. Origins must be listed explicitly.
            raise ValueError("cors_allowed_origins must list explicit origins, never '*'")
        if self.environment.is_production_like and not self.auth_cookie_secure:
            raise ValueError("auth_cookie_secure must be enabled in staging/production")
        if self.environment.is_production_like:
            jwt_signing_key = self.jwt_signing_key.get_secret_value()
            token_pepper = self.token_hash_pepper.get_secret_value()
            field_encryption_key = _decode_field_encryption_key(
                self.field_encryption_key.get_secret_value()
            )
            # Every secret: no value published in this repository (CI, tests, examples,
            # Compose), and secrets generated for this deployment must look random.
            # Messages name the setting, never the value (secret_strength.py).
            secret_problems = [
                *generated_secret_problems("jwt_signing_key", jwt_signing_key),
                *generated_secret_problems("token_hash_pepper", token_pepper),
                *provided_secret_problems(
                    "field_encryption_key", self.field_encryption_key.get_secret_value()
                ),
                *key_bytes_problems("field_encryption_key", field_encryption_key),
            ]
            for setting, value in (
                ("smtp_password", self.smtp_password),
                ("oauth_discord_client_secret", self.oauth_discord_client_secret),
                ("s3_access_key", self.s3_access_key),
                ("s3_secret_key", self.s3_secret_key),
                ("ai_openai_api_key", self.ai_openai_api_key),
                ("ai_anthropic_api_key", self.ai_anthropic_api_key),
            ):
                secret_problems += provided_secret_problems(
                    setting, value.get_secret_value() if value is not None else None
                )
            if _key_fingerprint_in(field_encryption_key, _DEVELOPMENT_FIELD_ENCRYPTION_KEY_SHA256):
                raise ValueError(
                    "field_encryption_key must not use the documented development key "
                    "in staging/production"
                )
            if _key_fingerprint_in(field_encryption_key, _KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256):
                # The message never contains the value or its fingerprint.
                raise ValueError(
                    "field_encryption_key must not use a publicly known test key "
                    "in staging/production"
                )
            if secret_problems:
                raise ValueError("; ".join(secret_problems))
            if hmac.compare_digest(jwt_signing_key.encode(), token_pepper.encode()):
                raise ValueError(
                    "jwt_signing_key and token_hash_pepper must be independent secrets"
                )
            if self.web_app_base_url.scheme != "https":
                raise ValueError(
                    "web_app_base_url must use HTTPS in staging/production"
                )
            if any(not origin.startswith("https://") for origin in self.cors_allowed_origins):
                raise ValueError(
                    "cors_allowed_origins must contain only HTTPS origins in "
                    "staging/production"
                )
            if (
                self.oauth_discord_redirect_uri is not None
                and self.oauth_discord_redirect_uri.scheme != "https"
            ):
                raise ValueError(
                    "oauth_discord_redirect_uri must use HTTPS in staging/production"
                )
            if self.s3_endpoint_url is not None and self.s3_endpoint_url.scheme != "https":
                raise ValueError(
                    "s3_endpoint_url must use HTTPS in staging/production"
                )
            if not self.smtp_use_ssl and not self.smtp_start_tls:
                raise ValueError(
                    "SMTP must use SSL or STARTTLS in staging/production"
                )
            # TLS and real credentials for every backing service; the messages name the
            # setting and the problem, never the URL or any part of a credential.
            problems = production_connection_problems(
                database_url=str(self.database_url),
                redis_url=str(self.redis_url),
                rabbitmq_url=self.rabbitmq_url,
            )
            if problems:
                raise ValueError("; ".join(problems))
        return self

    def db_pool_options(self) -> dict[str, int]:
        """Keyword arguments for create_async_engine: this process's pool limits."""
        return {"pool_size": self.db_pool_size, "max_overflow": self.db_max_overflow}

    @property
    def api_docs_are_enabled(self) -> bool:
        if self.api_docs_enabled is not None:
            return self.api_docs_enabled
        return not self.environment.is_production_like


@lru_cache
def get_settings() -> PlatformSettings:
    """Cached singleton — settings are read once per process, at startup."""
    return PlatformSettings()  # type: ignore[call-arg]  # populated from env
