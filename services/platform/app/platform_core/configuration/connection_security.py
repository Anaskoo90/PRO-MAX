"""Staging/production requirements for the connections to PostgreSQL, Redis and RabbitMQ.

Each check returns problems as plain sentences that name the setting and what is wrong,
never the URL or any part of a credential: settings errors end up in startup logs.

What is required in staging/production:

- PostgreSQL (asyncpg): ``ssl=verify-full`` (recommended: certificate and hostname) or
  ``ssl=verify-ca`` (certificate only) in the URL query, and a password. ``ssl=require`` is
  refused: asyncpg then checks the certificate only if a CA file happens to be found.
  The CA comes from the ``PGSSLROOTCERT`` environment variable or ``~/.postgresql/root.crt``,
  exactly where asyncpg looks (``asyncpg.connect_utils``); asyncpg never uses the system
  trust store. It must be a readable regular file holding at least one certificate.
  libpq-style ``sslmode``/``sslrootcert``/``sslcert``/``sslkey``/``sslcrl``/``sslpassword``
  in the URL are refused: SQLAlchemy passes them to ``asyncpg.connect()``, which rejects
  them at the first connection.
- Redis: the ``rediss://`` scheme (TLS, certificate verified by redis-py by default) and a
  password; ``ssl_cert_reqs`` may only be ``required`` and ``ssl_check_hostname`` may not
  be switched off.
- RabbitMQ: the ``amqps://`` scheme, a user other than ``guest`` and a password;
  certificate verification may not be switched off.

The drivers read URL parameter names (and asyncpg/redis-py these values) with exact case, so
a TLS parameter written in another case is refused rather than interpreted.

Passwords must be at least ``MIN_PASSWORD_LENGTH`` characters, not one of the
documented local-development values, and not any value published in this repository
(``secret_strength.KNOWN_PUBLIC_SECRET_SHA256``). Nothing here applies outside staging/production:
local, development and test keep plain URLs.
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from app.platform_core.configuration.secret_strength import is_publicly_known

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

_POSTGRES_TLS_MODES = frozenset({"verify-ca", "verify-full"})
# libpq connection options that asyncpg.connect() does not accept as keyword arguments.
_POSTGRES_UNSUPPORTED_URL_OPTIONS = (
    "sslmode",
    "sslrootcert",
    "sslcert",
    "sslkey",
    "sslcrl",
    "sslpassword",
)
_POSTGRES_TLS_OPTIONS = frozenset({"ssl", *_POSTGRES_UNSUPPORTED_URL_OPTIONS})
# Where asyncpg does read each of them (connect_utils: os.getenv("PGSSL...")).
_POSTGRES_OPTION_HINTS = {
    "sslmode": "use 'ssl=verify-full' or 'ssl=verify-ca'",
    "sslrootcert": "set the CA file with the PGSSLROOTCERT environment variable",
    "sslcert": "set the client certificate with the PGSSLCERT environment variable",
    "sslkey": "set the client key with the PGSSLKEY environment variable",
    "sslcrl": "set the revocation list with the PGSSLCRL environment variable",
    "sslpassword": "use an unencrypted client key file instead",
}
_REDIS_TLS_PREFIX = "ssl_"
_RABBITMQ_TLS_OPTIONS = frozenset(
    {"no_verify_ssl", "cafile", "capath", "cadata", "certfile", "keyfile"}
)


def _password_problems(setting: str, password: str | None) -> list[str]:
    if not password:
        return [f"{setting} must include a password in staging/production"]
    if password.lower() in _KNOWN_INSECURE_PASSWORDS:
        return [f"{setting} must not use a default or local-development password"]
    if is_publicly_known(password):
        return [f"{setting} password is publicly known (it is published in this repository)"]
    if len(password) < MIN_PASSWORD_LENGTH:
        return [
            f"{setting} password must be at least {MIN_PASSWORD_LENGTH} characters "
            "in staging/production"
        ]
    return []


def _query(url: str) -> dict[str, list[str]]:
    """The URL's query parameters with their names exactly as written (the drivers read
    them case-sensitively)."""
    return parse_qs(urlsplit(url).query)


def _miscased(setting: str, query: Mapping[str, list[str]], is_tls_option) -> list[str]:
    names = sorted(
        {name.lower() for name in query if name != name.lower() and is_tls_option(name.lower())}
    )
    return [f"{setting}: write the '{name}' parameter in lowercase" for name in names]


def database_url_problems(url: str) -> list[str]:
    parts = urlsplit(url)
    query = _query(url)
    problems = _miscased("database_url", query, _POSTGRES_TLS_OPTIONS.__contains__)
    for option in _POSTGRES_UNSUPPORTED_URL_OPTIONS:
        if option in query:
            problems.append(
                f"database_url: asyncpg does not accept '{option}' in the URL; "
                f"{_POSTGRES_OPTION_HINTS[option]}"
            )
    modes = query.get("ssl", [])
    if not modes or any(mode not in _POSTGRES_TLS_MODES for mode in modes):
        problems.append(
            "database_url must verify the server certificate in staging/production: add "
            "'ssl=verify-full' (recommended) or 'ssl=verify-ca' to the URL"
        )
    password = unquote(parts.password) if parts.password is not None else None
    return problems + _password_problems("database_url", password)


def postgres_ca_problems(
    environ: Mapping[str, str] | None = None, home: Path | None = None
) -> list[str]:
    """The CA file asyncpg will use for ssl=verify-ca/verify-full, checked the way asyncpg
    loads it: PGSSLROOTCERT if set (and not empty), otherwise ~/.postgresql/root.crt.
    Messages name the source, never the path or the file's contents."""
    environ = os.environ if environ is None else environ
    configured = environ.get("PGSSLROOTCERT")
    if configured:
        path, source = Path(configured), "the file named by PGSSLROOTCERT"
    else:
        try:
            base = Path.home() if home is None else home
        except (RuntimeError, KeyError):
            return [
                "database_url: no CA certificate for the database: set PGSSLROOTCERT "
                "(the home directory cannot be determined)"
            ]
        path, source = base / ".postgresql" / "root.crt", "~/.postgresql/root.crt"
        if not path.exists():
            return [
                "database_url: no CA certificate for the database: set PGSSLROOTCERT to "
                "the CA file of the database server (asyncpg ignores the system trust store)"
            ]
    if not path.exists():
        return [f"database_url: {source} does not exist"]
    if not path.is_file():
        return [f"database_url: {source} is not a regular file"]
    if not os.access(path, os.R_OK):
        return [f"database_url: {source} is not readable by this process"]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        context.load_verify_locations(cafile=str(path))
    except (ssl.SSLError, OSError, ValueError):
        return [f"database_url: {source} does not contain a valid certificate"]
    if context.cert_store_stats().get("x509", 0) == 0:
        return [f"database_url: {source} does not contain a CA certificate"]
    return []


def redis_url_problems(url: str) -> list[str]:
    parts = urlsplit(url)
    problems: list[str] = []
    if parts.scheme.lower() != "rediss":
        problems.append("redis_url must use TLS in staging/production: use the 'rediss://' scheme")
    query = _query(url)
    problems += _miscased("redis_url", query, lambda name: name.startswith(_REDIS_TLS_PREFIX))
    # redis-py verifies the certificate unless ssl_cert_reqs says otherwise, and accepts only
    # the exact values "none", "optional" and "required": only "required" keeps the check on.
    cert_reqs = query.get("ssl_cert_reqs", [])
    check_hostname = [value.lower() for value in query.get("ssl_check_hostname", [])]
    if any(value != "required" for value in cert_reqs) or any(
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
    problems += _miscased("rabbitmq_url", query, _RABBITMQ_TLS_OPTIONS.__contains__)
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
        + postgres_ca_problems()
        + redis_url_problems(redis_url)
        + rabbitmq_url_problems(rabbitmq_url)
    )
