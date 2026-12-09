"""Connection settings that satisfy the staging/production rules (TLS and real credentials).

The passwords are generated per call, so no credential-shaped literal lives in the
repository (the same reason the test field-encryption keys are generated at runtime).
"""

from __future__ import annotations

import secrets


def production_connection_env() -> dict[str, str]:
    """DATABASE_URL, REDIS_URL and RABBITMQ_URL as staging/production accept them."""
    database = secrets.token_urlsafe(24)
    redis = secrets.token_urlsafe(24)
    rabbitmq = secrets.token_urlsafe(24)
    return {
        "DATABASE_URL": (
            f"postgresql+asyncpg://guilddesk_app:{database}@db.internal:5432/guilddesk"
            "?ssl=verify-full"
        ),
        "REDIS_URL": f"rediss://:{redis}@redis.internal:6380/0",
        "RABBITMQ_URL": f"amqps://guilddesk_app:{rabbitmq}@rabbitmq.internal:5671/",
    }


def production_connection_settings() -> dict[str, str]:
    """The same values as PlatformSettings keyword arguments."""
    return {name.lower(): value for name, value in production_connection_env().items()}
