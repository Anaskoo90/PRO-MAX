"""Rotating the bot service secret without downtime: while
GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET_PREVIOUS is set, the backend accepts the old
secret as well as the new one, logs each use of the old one, and refuses everything else."""

from __future__ import annotations

import logging
import os

import pytest
from app.discord_integration.presentation.bot_authentication import require_bot_service_secret
from app.discord_integration.settings import DiscordIntegrationSettings
from app.platform_core.errors.api_exceptions import UnauthorizedError

from tests.production_connections import strong_secret


def test_only_the_current_secret_is_accepted_when_no_rotation_is_under_way() -> None:
    current = strong_secret()
    require_bot_service_secret(current, expected=current, previous=None)
    for wrong in (None, "", strong_secret(), current + "x", current[:-1]):
        with pytest.raises(UnauthorizedError):
            require_bot_service_secret(wrong, expected=current, previous=None)


def test_during_a_rotation_the_previous_secret_is_accepted_and_logged(caplog) -> None:
    current, previous = strong_secret(), strong_secret()
    with caplog.at_level(logging.WARNING):
        require_bot_service_secret(current, expected=current, previous=previous)
        assert "bot_secret_previous_used" not in caplog.text
        require_bot_service_secret(previous, expected=current, previous=previous)
    assert "bot_secret_previous_used" in caplog.text
    assert previous not in caplog.text and current not in caplog.text
    with pytest.raises(UnauthorizedError):
        require_bot_service_secret(strong_secret(), expected=current, previous=previous)


def _production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.platform_core.test_secret_strength import _production_env as base

    base(monkeypatch)
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "123456")
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET", strong_secret())


def test_production_accepts_a_strong_previous_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    current, previous = os.environ["GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET"], strong_secret()
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET_PREVIOUS", previous)

    settings = DiscordIntegrationSettings(_env_file=None)

    assert settings.bot_service_secret == current
    assert settings.previous_bot_service_secret == previous


@pytest.mark.parametrize("weak", ["dev-only-change-me", "short", "a" * 40])
def test_production_refuses_a_weak_or_published_previous_secret(
    monkeypatch: pytest.MonkeyPatch, weak: str
) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET_PREVIOUS", weak)

    with pytest.raises(ValueError) as raised:
        DiscordIntegrationSettings(_env_file=None)

    assert "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET_PREVIOUS" in str(raised.value)


def test_a_previous_secret_equal_to_the_current_one_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    current = os.environ["GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET"]
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET_PREVIOUS", current)

    assert DiscordIntegrationSettings(_env_file=None).previous_bot_service_secret is None
