"""Staging/production refuse unencrypted or unauthenticated connections to Postgres, Redis and
RabbitMQ at startup; local, development and test keep plain URLs. Error messages never
contain a URL or any part of a credential."""

from __future__ import annotations

import inspect
import os
import pathlib
import secrets
import ssl

import asyncpg
import asyncpg.connect_utils as asyncpg_connect_utils
import pytest
from app.platform_core.configuration.connection_security import (
    MIN_PASSWORD_LENGTH,
    database_url_problems,
    postgres_ca_problems,
    rabbitmq_url_problems,
    redis_url_problems,
)
from app.platform_core.configuration.settings import PlatformSettings
from cryptography.fernet import Fernet
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests.production_connections import (
    make_ca,
    pem,
    production_ca_file,
    production_connection_settings,
    strong_secret,
)


@pytest.fixture(autouse=True)
def _production_database_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    # Staging/production require a loadable CA for the database (PGSSLROOTCERT).
    monkeypatch.setenv("PGSSLROOTCERT", production_ca_file())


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
        "GUILDDESK_SECRET_JWT_SIGNING_KEY": strong_secret(),
        "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": strong_secret(),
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


@pytest.mark.parametrize("mode", ["verify-ca", "verify-full"])
def test_the_postgres_modes_that_verify_the_certificate_are_accepted(mode: str) -> None:
    url = f"postgresql+asyncpg://app:{_pw()}@db.internal:5432/guilddesk?ssl={mode}"
    assert database_url_problems(url) == []
    _settings("production", database_url=url)


# --- PostgreSQL --------------------------------------------------------------------------------

_DB = "postgresql+asyncpg://app:{pw}@db.internal:5432/guilddesk"


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
@pytest.mark.parametrize(
    "query", ["", "?ssl=require", "?ssl=disable", "?ssl=allow", "?ssl=prefer", "?ssl="]
)
def test_postgres_without_certificate_verification_is_refused(environment: str, query: str) -> None:
    # ssl=require is refused: asyncpg then checks the certificate only if a CA file happens
    # to be found, and otherwise encrypts without verifying (connect_utils, CERT_NONE).
    url = _DB.format(pw=_pw()) + query
    assert "database_url must verify the server certificate" in _refused(
        environment, database_url=url
    )


@pytest.mark.parametrize(
    ("option", "hint"),
    [
        ("sslmode=verify-full", "use 'ssl=verify-full' or 'ssl=verify-ca'"),
        ("sslrootcert=/etc/ca.crt", "PGSSLROOTCERT"),
        ("sslcert=/etc/client.crt", "PGSSLCERT"),
        ("sslkey=/etc/client.key", "PGSSLKEY"),
        ("sslcrl=/etc/root.crl", "PGSSLCRL"),
        ("sslpassword=x", "unencrypted client key"),
    ],
)
def test_libpq_tls_options_in_the_url_are_refused_with_the_right_pointer(
    option: str, hint: str
) -> None:
    # SQLAlchemy passes URL query options to asyncpg.connect(), which accepts none of these
    # (only ``ssl``): without this check they fail at the first connection instead.
    url = _DB.format(pw=_pw()) + f"?ssl=verify-full&{option}"
    name = option.split("=")[0]
    message = _refused("production", database_url=url)
    assert f"asyncpg does not accept '{name}' in the URL" in message
    assert hint in message


def test_asyncpg_really_rejects_a_libpq_option_passed_through_the_url() -> None:
    url = _DB.format(pw=_pw()) + "?ssl=verify-full&sslrootcert=/etc/ca.crt"
    _, kwargs = create_async_engine(url).dialect.create_connect_args(make_url(url))
    assert "sslrootcert" in kwargs
    assert "sslrootcert" not in inspect.signature(asyncpg.connect).parameters


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("?ssl=VERIFY-FULL", "database_url must verify the server certificate"),
        ("?SSL=verify-full", "write the 'ssl' parameter in lowercase"),
        ("?ssl=verify-full&SslMode=require", "write the 'sslmode' parameter in lowercase"),
    ],
)
def test_postgres_tls_parameters_must_be_written_in_lowercase(query: str, message: str) -> None:
    # asyncpg accepts only the exact lowercase spellings: refuse the others at startup.
    assert message in _refused("production", database_url=_DB.format(pw=_pw()) + query)


def test_asyncpg_rejects_an_uppercase_mode_itself() -> None:
    with pytest.raises(asyncpg.exceptions.ClientConfigurationError):
        _asyncpg_tls("VERIFY-FULL")


def test_a_second_ssl_value_cannot_weaken_the_first() -> None:
    url = _DB.format(pw=_pw()) + "?ssl=verify-full&ssl=disable"
    assert "database_url must verify the server certificate" in _refused(
        "production", database_url=url
    )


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
    url = _DB.format(pw=_pw()) + "?ssl=verify-full"
    engine = create_async_engine(url)
    _, kwargs = engine.dialect.create_connect_args(make_url(url))
    assert kwargs["ssl"] == "verify-full"


# --- asyncpg's own TLS context for the accepted modes ------------------------------------------


def _asyncpg_tls(mode: str) -> ssl.SSLContext:
    """The SSLContext asyncpg itself builds for ``ssl=<mode>`` (its connection-parameter
    parser, the code path asyncpg.connect() uses)."""
    _, params = asyncpg_connect_utils._parse_connect_dsn_and_args(
        dsn=None,
        host="db.internal",
        port=5432,
        user="app",
        password="x",
        passfile=None,
        database="guilddesk",
        ssl=mode,
        service=None,
        servicefile=None,
        direct_tls=None,
        server_settings=None,
        target_session_attrs=None,
        krbsrvname=None,
        gsslib=None,
    )
    return params.ssl


def test_verify_full_makes_asyncpg_check_the_certificate_and_the_hostname() -> None:
    context = _asyncpg_tls("verify-full")
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.cert_store_stats()["x509_ca"] == 1  # exactly the PGSSLROOTCERT CA


def test_verify_ca_makes_asyncpg_check_the_certificate_but_not_the_hostname() -> None:
    context = _asyncpg_tls("verify-ca")
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is False
    assert context.cert_store_stats()["x509_ca"] == 1


def test_without_a_ca_require_silently_stops_verifying_which_is_why_it_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.delenv("PGSSLROOTCERT")
    monkeypatch.setenv("HOME", str(tmp_path))  # no ~/.postgresql/root.crt
    assert _asyncpg_tls("require").verify_mode == ssl.CERT_NONE
    with pytest.raises(asyncpg.exceptions.ClientConfigurationError):
        _asyncpg_tls("verify-full")


# --- the database CA certificate ---------------------------------------------------------------


def _ca_problems(
    monkeypatch: pytest.MonkeyPatch, home: pathlib.Path, value: str | None
) -> list[str]:
    if value is None:
        monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    else:
        monkeypatch.setenv("PGSSLROOTCERT", value)
    monkeypatch.setenv("HOME", str(home))
    return postgres_ca_problems()


def test_a_valid_ca_from_pgsslrootcert_is_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    assert _ca_problems(monkeypatch, tmp_path, production_ca_file()) == []


def test_the_home_directory_ca_is_used_when_pgsslrootcert_is_not_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    (tmp_path / ".postgresql").mkdir()
    (tmp_path / ".postgresql" / "root.crt").write_bytes(pem(make_ca()[0]))
    assert _ca_problems(monkeypatch, tmp_path, None) == []
    assert _ca_problems(monkeypatch, tmp_path, "") == []  # empty counts as unset, as in asyncpg
    # It is the same file asyncpg itself looks for.
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))
    assert (
        asyncpg_connect_utils._dot_postgresql_path("root.crt")
        == (tmp_path / ".postgresql" / "root.crt").resolve()
    )


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda d: None, "no CA certificate for the database: set PGSSLROOTCERT"),
        (lambda d: str(d / "missing.crt"), "the file named by PGSSLROOTCERT does not exist"),
        (lambda d: str(d), "the file named by PGSSLROOTCERT is not a regular file"),
        (lambda d: _write(d / "empty.crt", b""), "does not contain a valid certificate"),
        (
            lambda d: _write(d / "junk.crt", b"not a certificate"),
            "does not contain a valid certificate",
        ),
        (
            lambda d: _write(
                d / "bad.crt", b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
            ),
            "does not contain a valid certificate",
        ),
    ],
)
def test_a_missing_or_unusable_ca_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, make, message: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    problems = _ca_problems(monkeypatch, home, make(tmp_path))
    assert len(problems) == 1 and message in problems[0]
    assert str(tmp_path) not in problems[0]  # never the path


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_an_unreadable_ca_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    path = _write(tmp_path / "root.crt", pem(make_ca()[0]))
    os.chmod(path, 0)
    assert "is not readable by this process" in _ca_problems(monkeypatch, tmp_path, path)[0]


def test_startup_is_refused_without_a_usable_ca(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setenv("PGSSLROOTCERT", _write(tmp_path / "junk.crt", b"-----BEGIN"))
    message = _refused("production")
    assert "PGSSLROOTCERT does not contain a valid certificate" in message
    assert "-----BEGIN" not in message


def test_local_development_and_test_need_no_ca(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.delenv("PGSSLROOTCERT")
    monkeypatch.setenv("HOME", str(tmp_path))
    for environment in NOT_PRODUCTION:
        PlatformSettings(  # type: ignore[call-arg]
            _env_file=None,
            environment=environment,
            database_url="postgresql+asyncpg://guilddesk:guilddesk@localhost:5432/guilddesk",
            redis_url="redis://localhost:6379/0",
            GUILDDESK_SECRET_JWT_SIGNING_KEY=strong_secret(),
            GUILDDESK_SECRET_TOKEN_HASH_PEPPER=strong_secret(),
            GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        )


def _write(path: pathlib.Path, data: bytes) -> str:
    path.write_bytes(data)
    return str(path)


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


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("?ssl_cert_reqs=REQUIRED", "must not turn off TLS certificate verification"),
        ("?ssl_cert_reqs=cert_required", "must not turn off TLS certificate verification"),
        ("?SSL_CERT_REQS=none", "write the 'ssl_cert_reqs' parameter in lowercase"),
        ("?Ssl_Check_Hostname=false", "write the 'ssl_check_hostname' parameter in lowercase"),
    ],
)
def test_redis_tls_parameters_use_the_exact_spelling_redis_py_reads(
    query: str, message: str
) -> None:
    # redis-py reads parameter names case-sensitively and accepts only the exact values
    # "none", "optional" and "required" for ssl_cert_reqs (anything else raises at connect).
    url = f"rediss://:{_pw()}@redis.internal:6380/0{query}"
    assert any(message in problem for problem in redis_url_problems(url))
    _refused("production", redis_url=url)


def test_redis_py_itself_rejects_other_spellings_of_required() -> None:
    from redis.asyncio.connection import SSLConnection
    from redis.exceptions import RedisError

    with pytest.raises(RedisError):
        SSLConnection(host="redis.internal", ssl_cert_reqs="REQUIRED")


def test_the_explicit_required_value_is_accepted() -> None:
    url = f"rediss://:{_pw()}@redis.internal:6380/0?ssl_cert_reqs=required&ssl_check_hostname=true"
    assert redis_url_problems(url) == []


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
            GUILDDESK_SECRET_JWT_SIGNING_KEY=strong_secret(),
            GUILDDESK_SECRET_TOKEN_HASH_PEPPER=strong_secret(),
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


@pytest.mark.parametrize("query", ["?NO_VERIFY_SSL=1", "?CAfile=/etc/ca.crt"])
def test_rabbitmq_tls_parameters_must_be_written_in_lowercase(query: str) -> None:
    # aiormq reads its query parameters case-sensitively: an uppercase NO_VERIFY_SSL would be
    # silently ignored, so it is refused rather than guessed at.
    url = f"amqps://app:{_pw()}@mq.internal:5671/{query}"
    name = query[1:].split("=")[0].lower()
    assert f"write the '{name}' parameter in lowercase" in _refused("production", rabbitmq_url=url)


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
        GUILDDESK_SECRET_JWT_SIGNING_KEY=strong_secret(),
        GUILDDESK_SECRET_TOKEN_HASH_PEPPER=strong_secret(),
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
            GUILDDESK_SECRET_JWT_SIGNING_KEY=strong_secret(),
            GUILDDESK_SECRET_TOKEN_HASH_PEPPER=strong_secret(),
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
