"""
Bot configuration, read from environment variables / a local `.env` file
(never committed with real secrets — see .env.example for the template).

Mirrors the platform's own configuration approach (pydantic-settings), kept
independent: this bot has its own settings model rather than importing
services/platform's, since the two are meant to evolve and deploy
separately.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import ENV_FILE_SENTINEL

from discord_bot.utils.secret_strength import (
    generated_secret_problems,
    provided_secret_problems,
)

_ENV_FILE = Path(__file__).resolve().parent / ".env"

# Local/test only; published in .env.example and Compose, so refused in staging/production.
_DEVELOPMENT_PLATFORM_SERVICE_SECRET = "dev-only-change-me"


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


class DiscordBotSettings(BaseSettings):
    # Absolute path, not a bare ".env": pydantic-settings resolves a
    # relative env_file against the process's current working directory,
    # which would silently do nothing if the bot is launched from anywhere
    # other than this package's own folder.
    # hide_input_in_errors: validation errors must never echo configuration values (tokens,
    # shared secrets) into startup logs.
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # Required, no default (review finding F4): the staging/production checks below must not be
    # skipped because a deployment forgot to set ENVIRONMENT.
    environment: Literal["local", "test", "staging", "production"]
    discord_bot_token: SecretStr = Field(min_length=1)
    discord_application_id: int
    # Ignored since commands are synced to every guild the bot is in (kept so existing
    # .env files still load; a non-zero value is logged as ignored at startup).
    discord_guild_id: int | None = None
    # Delete GLOBAL copies of this bot's own commands, left behind by releases that synced
    # globally (they show up next to the per-guild copies as duplicates). Only commands whose
    # name and type match a command this bot defines are touched.
    discord_cleanup_stale_global_commands: bool = True
    api_url: str = "http://127.0.0.1:8000"

    # Shared secret sent as X-GuildDesk-Bot-Secret on every call to the
    # backend's bot-facing Discord Integration endpoints — must match the
    # backend's DiscordIntegrationSettings.discord_bot_service_secret.
    # Unset means: local/test use the same documented development value the backend uses,
    # so a fresh setup works; staging/production refuse to start. A value that is set must
    # be random-looking and not published in this repository there (secret_strength.py).
    platform_service_secret: SecretStr | None = None

    def __init__(self, **values: Any) -> None:
        env_file = values.get("_env_file", ENV_FILE_SENTINEL)
        if env_file is ENV_FILE_SENTINEL:
            env_file = type(self).model_config.get("env_file")
        _refuse_conflicting_environment_variables(env_file)  # before any source is read
        super().__init__(**values)

    @model_validator(mode="after")
    def _validate_production_constraints(self) -> Self:
        if self.environment not in {"staging", "production"}:
            if self.platform_service_secret is None:
                self.platform_service_secret = SecretStr(_DEVELOPMENT_PLATFORM_SERVICE_SECRET)
            return self

        if self.discord_application_id <= 0:
            raise ValueError("discord_application_id must be configured in staging/production")
        bot_token = self.discord_bot_token.get_secret_value()
        if bot_token == "your-bot-token-here" or len(bot_token.strip()) < 32:
            raise ValueError(
                "discord_bot_token must contain at least 32 non-placeholder characters "
                "in staging/production"
            )
        problems = provided_secret_problems("discord_bot_token", bot_token)
        problems += generated_secret_problems(
            "platform_service_secret",
            self.platform_service_secret.get_secret_value()
            if self.platform_service_secret is not None
            else None,
        )
        if problems:
            raise ValueError("; ".join(problems))

        api_url = urlsplit(self.api_url)
        if api_url.scheme != "https" or not api_url.hostname:
            raise ValueError("api_url must use HTTPS in staging/production")
        if api_url.username or api_url.password:
            raise ValueError("api_url must not contain embedded credentials")
        return self


    @property
    def service_secret(self) -> str:
        if self.platform_service_secret is None:  # unreachable after validation
            raise RuntimeError("platform_service_secret is not configured")
        return self.platform_service_secret.get_secret_value()


@lru_cache
def get_settings() -> DiscordBotSettings:
    return DiscordBotSettings()
