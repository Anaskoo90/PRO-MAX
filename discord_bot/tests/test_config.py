from __future__ import annotations

import pytest
from pydantic import ValidationError

from discord_bot.config import DiscordBotSettings


def _settings(**overrides) -> DiscordBotSettings:
    values = {
        "environment": "local",
        "discord_bot_token": "local-token",
        "discord_application_id": 0,
        "api_url": "http://127.0.0.1:8000",
        "platform_service_secret": "dev-only-change-me",
    }
    values.update(overrides)
    return DiscordBotSettings(_env_file=None, **values)


def test_local_profile_keeps_development_defaults() -> None:
    settings = _settings()

    assert settings.environment == "local"
    assert settings.platform_service_secret == "dev-only-change-me"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_production_like_profiles_reject_the_default_service_secret(environment: str) -> None:
    with pytest.raises(ValidationError, match="platform_service_secret"):
        _settings(
            environment=environment,
            discord_bot_token="t" * 64,
            discord_application_id=123456,
            api_url="https://api.example.com",
        )


def test_production_rejects_a_placeholder_bot_token() -> None:
    with pytest.raises(ValidationError, match="discord_bot_token"):
        _settings(
            environment="production",
            discord_bot_token="your-bot-token-here",
            discord_application_id=123456,
            api_url="https://api.example.com",
            platform_service_secret="s" * 32,
        )


@pytest.mark.parametrize(
    "api_url",
    ["http://api.example.com", "https://user:password@api.example.com"],
)
def test_production_rejects_an_insecure_api_url(api_url: str) -> None:
    with pytest.raises(ValidationError, match="api_url"):
        _settings(
            environment="production",
            discord_bot_token="t" * 64,
            discord_application_id=123456,
            api_url=api_url,
            platform_service_secret="s" * 32,
        )


def test_production_accepts_strong_secure_configuration() -> None:
    settings = _settings(
        environment="production",
        discord_bot_token="t" * 64,
        discord_application_id=123456,
        api_url="https://api.example.com",
        platform_service_secret="s" * 32,
    )

    assert settings.environment == "production"


# --- review finding F4: ENVIRONMENT must be set explicitly -----------------------------------


def _without_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.upper() == "ENVIRONMENT":
            monkeypatch.delenv(name)


def test_a_missing_environment_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """It used to default to "local", silently skipping every staging/production check."""
    _without_environment(monkeypatch)
    with pytest.raises(ValidationError, match="environment"):
        DiscordBotSettings(
            _env_file=None,
            discord_bot_token="t" * 64,
            discord_application_id=123456,
            platform_service_secret="dev-only-change-me",  # would be refused in production
        )


@pytest.mark.parametrize("value", ["", "Production", "prod", " production", "development"])
def test_invalid_environment_values_refuse_to_start(value: str) -> None:
    with pytest.raises(ValidationError, match="environment"):
        _settings(environment=value)


def test_validation_errors_never_echo_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    token = "secret-bot-token-" + "x" * 40
    shared = "secret-shared-value-" + "y" * 40
    _without_environment(monkeypatch)
    with pytest.raises(ValidationError) as raised:
        DiscordBotSettings(
            _env_file=None,
            discord_bot_token=token,
            discord_application_id=-1,
            platform_service_secret=shared,
        )
    text = f"{raised.value}{raised.value!r}"
    leaked = token in text or shared in text
    assert not leaked, "the validation error echoes a secret"


def test_the_bot_process_refuses_to_start_without_environment(tmp_path) -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    assert not (repo_root / "discord_bot" / ".env").exists(), "a local .env would mask this test"
    env = {k: v for k, v in os.environ.items() if k.upper() != "ENVIRONMENT"}
    env.update(
        DISCORD_BOT_TOKEN="t" * 64, DISCORD_APPLICATION_ID="123456", PYTHONPATH=str(repo_root)
    )
    result = subprocess.run(
        [sys.executable, "-m", "discord_bot.bot"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = result.stderr + result.stdout
    refused = result.returncode != 0
    names_it = "environment" in output
    leaked = "t" * 64 in output
    assert refused, "the bot started without ENVIRONMENT"
    assert names_it, "the bot did not say why"
    assert not leaked, "the bot printed its token"


def test_conflicting_environment_spellings_refuse_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENVIRONMENT=production with environment=local used to start as "local"."""
    _without_environment(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("environment", "local")
    with pytest.raises(ValueError, match="more than once"):
        DiscordBotSettings(_env_file=None, discord_bot_token="t" * 64, discord_application_id=1)


def test_conflicting_environment_spellings_in_the_env_file_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _without_environment(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text("ENVIRONMENT=production\nenvironment=local\n")
    with pytest.raises(ValueError, match="more than once"):
        DiscordBotSettings(_env_file=env_file, discord_bot_token="t" * 64, discord_application_id=1)
