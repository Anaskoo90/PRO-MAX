"""
Discord Integration settings — extends PlatformSettings for the two values
this context needs beyond the base (per configuration/settings.py's own
documented extension pattern; PlatformSettings itself is untouched).

Constructed once in app/main.py, independently from the shared `settings`
object every other module receives, reading the same .env file.
"""

from __future__ import annotations

from typing import Self

from pydantic import Field, SecretStr, model_validator

from app.platform_core.configuration.secret_strength import generated_secret_problems
from app.platform_core.configuration.settings import PlatformSettings

# Local/test only; published in .env.example and Compose, so refused in staging/production.
_DEVELOPMENT_BOT_SERVICE_SECRET = "dev-only-change-me"


class DiscordIntegrationSettings(PlatformSettings):
    # Discord application/client id, used only to build the bot-invite URL
    # returned by request_setup_token. Defaulted (not required) so this
    # context constructs cleanly in any environment that hasn't configured
    # Discord yet — same "construct successfully with a dev default" spirit
    # as JwtTokenService's hardcoded dev signing key in identity/composition.py.
    discord_application_id: str = ""

    # Shared secret presented by the bot process on every call to the
    # bot-facing endpoints (presentation/bot_authentication.py) — the only
    # auth mechanism between the one trusted bot process and the backend;
    # see the Discord Setup Wizard design doc's Permission Model section.
    # Unset means: local/test use the documented development value (the bot defaults to
    # the same one, so a fresh setup works); staging/production refuse to start. A value
    # that is set must be random-looking and not published in this repository there
    # (configuration/secret_strength.py, PR 1).
    discord_bot_service_secret: SecretStr | None = Field(
        default=None,
        validation_alias="GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET",
    )

    @model_validator(mode="after")
    def _validate_discord_production_constraints(self) -> Self:
        if not self.environment.is_production_like:
            if self.discord_bot_service_secret is None:
                self.discord_bot_service_secret = SecretStr(_DEVELOPMENT_BOT_SERVICE_SECRET)
            return self

        bot_secret = (
            self.discord_bot_service_secret.get_secret_value()
            if self.discord_bot_service_secret is not None
            else None
        )
        problems = generated_secret_problems(
            "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET", bot_secret
        )
        if problems:
            raise ValueError("; ".join(problems))
        if self.discord_application_id.strip() in {"", "0"}:
            raise ValueError(
                "discord_application_id must be configured in staging/production"
            )
        return self

    @property
    def bot_service_secret(self) -> str:
        if self.discord_bot_service_secret is None:  # unreachable after validation
            raise RuntimeError("discord_bot_service_secret is not configured")
        return self.discord_bot_service_secret.get_secret_value()
