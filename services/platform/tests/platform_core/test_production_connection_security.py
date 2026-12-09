"""Staging/production refuse unencrypted or unauthenticated connections to Postgres, Redis and
RabbitMQ at startup; local, development and test keep plain URLs. Error messages never
contain a URL or any part of a credential."""

from __future__ import annotations

import secrets

import pytest
from app.platform_core.configuration.connection_security import (
    MIN_PASSWORD_LENGTH,
    database_url_problems,
    rabbitmq_url_problems,
    redis_url_problems,
)
from app.platform_core.configuration.settings import PlatformSettings
from cryptography.fernet import Fernet
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests.production_connections import production_connection_settings

PRODUCTION_LIKE = ["staging", "production"]
NOT_PRODUCTION = ["local", "development", "test"]


def _pw() -> str:
    return secrets.token_urlsafe(24)


def _settings(environment: str, **overrides: str) -> PlatformSettings:
    values: dict[str, object] = {
        "environment": environment,
        "cors_allowed_origins": ["https://app.example.com"],
        "smtp_host": "smtp.example.com",
        "smtp_start_tls": True,
        "storage_backend": "s3",
        "s3_bucket": "bucket",
        "web_app_base_url": "https://app.example.com",
        "jwt_signing_key": "p" * 40,
        "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": "q" * 40,
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        **production_connection_settings(),
    }
    values.update(overrides)
    return PlatformSettings(_env_file=None, **values)  # type: ignore[arg-type]


def _refused(environment: str, **overrides: str) -> str:
    with pytest.raises(ValidationError) as error:
        _settings(environment, **overrides)
    return str(error.value)


# --- the valid production configuration --------------------------------------------------------


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
def test_tls_urls_with_real_credentials_are_accepted(environment: str) -> None:
    settings = _settings(environment)
    assert str(settings.redis_url).startswith("rediss://")
    assert settings.rabbitmq_url.startswith("amqps://")


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_every_postgres_tls_mode_that_encrypts_is_accepted(mode: str) -> None:
    url = f"postgresql+asyncpg://app:{_pw()}@db.internal:5432/guilddesk?ssl={mode}"
    assert database_url_problems(url) == []
    _settings("production", database_url=url)


# --- PostgreSQL --------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
@pytest.mark.parametrize("query", ["", "?ssl=disable", "?ssl=allow", "?ssl=prefer", "?ssl="])
def test_postgres_without_required_tls_is_refused(environment: str, query: str) -> None:
    url = f"postgresql+asyncpg://app:{_pw()}@db.internal:5432/guilddesk{query}"
    assert "database_url must require TLS" in _refused(environment, database_url=url)


def test_libpq_sslmode_is_refused_with_a_pointer_to_ssl() -> None:
    # asyncpg rejects sslmode at the first connection; refuse it at startup instead.
    url = f"postgresql+asyncpg://app:{_pw()}@db.internal:5432/guilddesk?sslmode=require"
    assert "does not accept 'sslmode'" in _refused("production", database_url=url)


def test_a_second_ssl_value_cannot_weaken_the_first() -> None:
    url = f"postgresql+asyncpg://app:{_pw()}@db/guilddesk?ssl=verify-full&ssl=disable"
    assert "database_url must require TLS" in _refused("production", database_url=url)


@pytest.mark.parametrize(
    ("password", "message"),
    [
        ("", "must include a password"),
        ("guilddesk", "default or local-development password"),
        ("postgres", "default or local-development password"),
        ("short-pass", f"at least {MIN_PASSWORD_LENGTH} characters"),
    ],
)
def test_postgres_password_must_be_real(password: str, message: str) -> None:
    userinfo = f"app:{password}" if password else "app"
    url = f"postgresql+asyncpg://{userinfo}@db.internal:5432/guilddesk?ssl=verify-full"
    assert message in _refused("production", database_url=url)


def test_the_tls_mode_reaches_asyncpg_unchanged() -> None:
    """What the check accepts is what the driver enforces: SQLAlchemy hands ssl to asyncpg."""
    url = f"postgresql+asyncpg://app:{_pw()}@db.internal:5432/guilddesk?ssl=verify-full"
    engine = create_async_engine(url)
    _, kwargs = engine.dialect.create_connect_args(make_url(url))
    assert kwargs["ssl"] == "verify-full"


# --- Redis -------------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
def test_plain_redis_is_refused(environment: str) -> None:
    message = _refused(environment, redis_url=f"redis://:{_pw()}@redis.internal:6379/0")
    assert "redis_url must use TLS" in message


def test_redis_without_a_password_is_refused() -> None:
    message = _refused("production", redis_url="rediss://redis.internal:6380/0")
    assert "redis_url must include a password" in message


@pytest.mark.parametrize(
    "query", ["?ssl_cert_reqs=none", "?ssl_cert_reqs=optional", "?ssl_check_hostname=false"]
)
def test_redis_certificate_checks_cannot_be_turned_off(query: str) -> None:
    url = f"rediss://:{_pw()}@redis.internal:6380/0{query}"
    assert "must not turn off TLS certificate verification" in redis_url_problems(url)[0]
    _refused("production", redis_url=url)


def test_rediss_makes_the_client_verify_the_server_certificate() -> None:
    client = Redis.from_url(f"rediss://:{_pw()}@redis.internal:6380/0")
    kwargs = client.connection_pool.connection_kwargs
    assert client.connection_pool.connection_class.__name__ == "SSLConnection"
    assert kwargs.get("ssl_cert_reqs", "required") == "required"


# --- RabbitMQ ----------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
def test_the_default_guest_rabbitmq_url_is_refused(environment: str) -> None:
    # The field's default is amqp://guest:guest@localhost: an unset RABBITMQ_URL must not
    # silently fall back to it.
    message = _refused(environment, rabbitmq_url="amqp://guest:guest@localhost:5672/")
    assert "rabbitmq_url must use TLS" in message
    assert "not 'guest'" in message


def test_an_unset_rabbitmq_url_is_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    values = production_connection_settings()
    del values["rabbitmq_url"]
    with pytest.raises(ValidationError, match="rabbitmq_url must use TLS"):
        PlatformSettings(  # type: ignore[arg-type]
            _env_file=None,
            environment="production",
            cors_allowed_origins=["https://app.example.com"],
            smtp_host="smtp.example.com",
            smtp_start_tls=True,
            storage_backend="s3",
            s3_bucket="bucket",
            web_app_base_url="https://app.example.com",
            jwt_signing_key="p" * 40,
            GUILDDESK_SECRET_TOKEN_HASH_PEPPER="q" * 40,
            GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
            **values,
        )


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("amqp://app:{pw}@mq.internal:5672/", "rabbitmq_url must use TLS"),
        ("amqps://guest:{pw}@mq.internal:5671/", "not 'guest'"),
        ("amqps://mq.internal:5671/", "not 'guest'"),
        ("amqps://app@mq.internal:5671/", "must include a password"),
        ("amqps://app:{pw}@mq.internal:5671/?no_verify_ssl=1", "certificate verification"),
        ("amqps://app:{pw}@mq.internal:5671/?no_verify_ssl=yes", "certificate verification"),
    ],
)
def test_insecure_rabbitmq_urls_are_refused(url: str, message: str) -> None:
    url = url.format(pw=_pw())
    assert any(message in problem for problem in rabbitmq_url_problems(url))
    assert message in _refused("production", rabbitmq_url=url)


# --- nothing leaks, nothing changes outside production -----------------------------------------


def test_errors_never_contain_the_url_or_the_credentials() -> None:
    secret = "Sup3r-Secret-Value-" + secrets.token_hex(8)
    message = _refused(
        "production",
        database_url=f"postgresql+asyncpg://dbuser:{secret}@db.internal:5432/guilddesk",
        redis_url=f"redis://:{secret}@redis.internal:6379/0",
        rabbitmq_url=f"amqp://mquser:{secret}@mq.internal:5672/",
    )
    for fragment in (secret, "db.internal", "redis.internal", "mq.internal", "dbuser", "mquser"):
        assert fragment not in message
    # All three problems are reported at once, so one restart shows everything to fix.
    for setting in ("database_url", "redis_url", "rabbitmq_url"):
        assert setting in message


@pytest.mark.parametrize("environment", NOT_PRODUCTION)
def test_local_development_and_test_keep_plain_urls(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    settings = PlatformSettings(  # type: ignore[call-arg]
        _env_file=None,
        environment=environment,
        database_url="postgresql+asyncpg://guilddesk:guilddesk@localhost:5432/guilddesk",
        redis_url="redis://localhost:6379/0",
        jwt_signing_key="p" * 40,
        GUILDDESK_SECRET_TOKEN_HASH_PEPPER="q" * 40,
        GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    )
    assert settings.rabbitmq_url == "amqp://guest:guest@localhost:5672/"


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
@pytest.mark.parametrize("missing", ["database_url", "redis_url"])
def test_a_missing_connection_url_is_refused(
    monkeypatch: pytest.MonkeyPatch, environment: str, missing: str
) -> None:
    monkeypatch.delenv(missing.upper(), raising=False)
    values = production_connection_settings()
    del values[missing]
    with pytest.raises(ValidationError) as error:
        PlatformSettings(  # type: ignore[arg-type]
            _env_file=None,
            environment=environment,
            jwt_signing_key="p" * 40,
            GUILDDESK_SECRET_TOKEN_HASH_PEPPER="q" * 40,
            GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
            **values,
        )
    assert any(e["loc"] == (missing,) and e["type"] == "missing" for e in error.value.errors())


@pytest.mark.parametrize(
    ("setting", "value"),
    [("database_url", "not a url"), ("redis_url", "http://redis.internal:6379/0")],
)
def test_malformed_connection_urls_are_refused(setting: str, value: str) -> None:
    with pytest.raises(ValidationError, match=setting):
        _settings("production", **{setting: value})
