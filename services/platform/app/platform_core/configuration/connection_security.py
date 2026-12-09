"""Staging/production requirements for the connections to PostgreSQL, Redis and RabbitMQ.

Each check returns problems as plain sentences that name the setting and what is wrong,
never the URL or any part of a credential: settings errors end up in startup logs.

What is required in staging/production:

- PostgreSQL (asyncpg): ``ssl=require``, ``ssl=verify-ca`` or ``ssl=verify-full`` in the URL
  query, and a password. asyncpg does not understand libpq's ``sslmode`` (it fails at the
  first connection), so that spelling is refused with a pointer to ``ssl``.
  ``verify-full`` is recommended: ``require`` encrypts but does not check the server
  certificate.
- Redis: the ``rediss://`` scheme (TLS, certificate verified by redis-py by default) and a
  password; ``ssl_cert_reqs`` may not switch the certificate check off.
- RabbitMQ: the ``amqps://`` scheme, a user other than ``guest`` and a password;
  certificate verification may not be switched off.

Passwords must be at least ``MIN_PASSWORD_LENGTH`` characters and not one of the
documented local-development values. Nothing here applies outside staging/production:
local, development and test keep plain URLs.
"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

MIN_PASSWORD_LENGTH = 16

# Passwords used by this repository's local configuration or as vendor defaults. Most are
# also shorter than MIN_PASSWORD_LENGTH; the list makes the error message precise.
_KNOWN_INSECURE_PASSWORDS = frozenset(
    {
        "guest",
        "guilddesk",
        "postgres",
        "password",
        "redis",
        "changeme",
        "change-me",
        "guilddesk-dev-secret",
    }
)

_POSTGRES_TLS_MODES = frozenset({"require", "verify-ca", "verify-full"})


def _password_problems(setting: str, password: str | None) -> list[str]:
    if not password:
        return [f"{setting} must include a password in staging/production"]
    if password.lower() in _KNOWN_INSECURE_PASSWORDS:
        return [f"{setting} must not use a default or local-development password"]
    if len(password) < MIN_PASSWORD_LENGTH:
        return [
            f"{setting} password must be at least {MIN_PASSWORD_LENGTH} characters "
            "in staging/production"
        ]
    return []


def _query(url: str) -> dict[str, list[str]]:
    return {key.lower(): values for key, values in parse_qs(urlsplit(url).query).items()}


def database_url_problems(url: str) -> list[str]:
    parts = urlsplit(url)
    query = _query(url)
    problems: list[str] = []
    if "sslmode" in query:
        problems.append(
            "database_url: asyncpg does not accept 'sslmode'; use 'ssl=verify-full' "
            "(or 'ssl=require')"
        )
    modes = [mode.lower() for mode in query.get("ssl", [])]
    if not modes or any(mode not in _POSTGRES_TLS_MODES for mode in modes):
        problems.append(
            "database_url must require TLS in staging/production: add 'ssl=verify-full' "
            "(recommended), 'ssl=verify-ca' or 'ssl=require' to the URL"
        )
    password = unquote(parts.password) if parts.password is not None else None
    return problems + _password_problems("database_url", password)


def redis_url_problems(url: str) -> list[str]:
    parts = urlsplit(url)
    problems: list[str] = []
    if parts.scheme.lower() != "rediss":
        problems.append("redis_url must use TLS in staging/production: use the 'rediss://' scheme")
    # redis-py verifies the certificate unless ssl_cert_reqs says otherwise; only
    # "required" keeps the check on.
    cert_reqs = [value.lower() for value in _query(url).get("ssl_cert_reqs", [])]
    check_hostname = [value.lower() for value in _query(url).get("ssl_check_hostname", [])]
    if any(value not in {"required", "cert_required"} for value in cert_reqs) or any(
        value not in {"true", "1", "yes", "on"} for value in check_hostname
    ):
        problems.append("redis_url must not turn off TLS certificate verification")
    password = unquote(parts.password) if parts.password is not None else None
    return problems + _password_problems("redis_url", password)


def rabbitmq_url_problems(url: str) -> list[str]:
    parts = urlsplit(url)
    problems: list[str] = []
    if parts.scheme.lower() != "amqps":
        problems.append(
            "rabbitmq_url must use TLS in staging/production: use the 'amqps://' scheme"
        )
    query = _query(url)
    # aiormq verifies the certificate only when no_verify_ssl is absent or exactly "0".
    if any(value != "0" for value in query.get("no_verify_ssl", [])):
        problems.append("rabbitmq_url must not turn off TLS certificate verification")
    username = unquote(parts.username) if parts.username else ""
    if not username or username.lower() == "guest":
        problems.append("rabbitmq_url must name a dedicated user, not 'guest'")
    password = unquote(parts.password) if parts.password is not None else None
    return problems + _password_problems("rabbitmq_url", password)


def production_connection_problems(
    *, database_url: str, redis_url: str, rabbitmq_url: str
) -> list[str]:
    return (
        database_url_problems(database_url)
        + redis_url_problems(redis_url)
        + rabbitmq_url_problems(rabbitmq_url)
    )
