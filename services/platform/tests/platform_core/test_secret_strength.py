"""PR 1 (finding S1): staging/production refuse every publicly known or weak secret.

The repository is public, so every secret value written anywhere in it - CI, Compose,
.env.example, code defaults, test fixtures - is known to anyone. These tests prove that
each such value is refused for every secret setting in staging/production, that weak
hand-written values are refused too, that local and test keep working with the documented
development values, and that no error message or repr ever shows a secret.

No secret value is written in this file: published values are read from the repository
(tests/published_secrets.py), strong ones are generated at run time.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from urllib.parse import quote

import pytest
from app.discord_integration.settings import DiscordIntegrationSettings
from app.identity.application.authentication import AuthPolicy
from app.platform_core.configuration import secret_strength
from app.platform_core.configuration.secret_strength import (
    KNOWN_PUBLIC_SECRET_SHA256,
    generated_secret_problems,
    is_publicly_known,
    key_bytes_problems,
    provided_secret_problems,
    secret_fingerprint,
)
from app.platform_core.configuration.settings import PlatformSettings
from cryptography.fernet import Fernet

from tests.production_connections import (
    production_connection_env,
    production_secret_env,
    strong_secret,
)
from tests.published_secrets import REPOSITORY_ROOT, PublishedSecret, published_secrets

# Placeholders in the parametrised settings below (objects, not strings, so the repository
# scan never mistakes them for published values).
_VALUE = object()
_STRONG = object()

_PUBLISHED = published_secrets()
_DISTINCT_PUBLISHED = sorted({secret.value for secret in _PUBLISHED})


def _label(value: str) -> str:
    """Test ids show where a value is published, never the value."""
    places = sorted({f"{s.setting}@{s.location}" for s in _PUBLISHED if s.value == value})
    return f"{places[0]}(+{len(places) - 1})" if places else secret_fingerprint(value)[:12]


def _production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete staging/production configuration that is accepted as it stands."""
    for name in list(os.environ):
        if name.upper() in {"ENVIRONMENT", "PGSSLROOTCERT"} or name.upper().startswith(
            ("GUILDDESK_", "SMTP_", "S3_", "AI_", "OAUTH_", "DISCORD_")
        ):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["https://app.example.com"]')
    monkeypatch.setenv("WEB_APP_BASE_URL", "https://app.example.com")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_START_TLS", "true")
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_BUCKET", "guilddesk-production")
    for name, value in {**production_connection_env(), **production_secret_env()}.items():
        monkeypatch.setenv(name, value)


def _assert_not_shown(value: str, text: str, *setting_names: str) -> None:
    """The message names the setting; a published value can be a word inside that name
    (for example "password" in smtp_password), so the names are removed before looking."""
    for name in setting_names:
        text = text.replace(name, "")
    assert value not in text, "the error shows the secret"


def _refused(monkeypatch: pytest.MonkeyPatch, settings_class=PlatformSettings) -> str:
    with pytest.raises(ValueError) as raised:
        settings_class(_env_file=None)
    return f"{raised.value}{raised.value!r}"


# --- the registry covers everything the repository publishes --------------------------------


def test_the_scan_finds_the_published_secrets() -> None:
    """Guards the scanner itself: if it silently stopped finding values, every test below
    would pass vacuously."""
    settings_found = {secret.setting.lower() for secret in _PUBLISHED}
    assert len(_DISTINCT_PUBLISHED) >= 20
    for expected in (
        "guilddesk_secret_jwt_signing_key",
        "guilddesk_secret_token_hash_pepper",
        "guilddesk_secret_field_encryption_key",
        "guilddesk_secret_discord_bot_service_secret",
        "platform_service_secret",
        "discord_bot_token",
        "database_url password",
    ):
        assert expected in settings_found, f"the scan no longer finds {expected}"
    locations = {secret.location for secret in _PUBLISHED}
    assert ".github/workflows/backend-ci.yml" in locations
    assert "infrastructure/docker/docker-compose.yml" in locations
    assert "services/platform/.env.example" in locations


def test_every_published_secret_is_registered_as_publicly_known() -> None:
    """Fails when someone adds a secret-shaped literal without listing its fingerprint.
    Fix: generate the value at run time (tests/production_connections.strong_secret), or,
    for a deliberate public placeholder, add its SHA-256 to KNOWN_PUBLIC_SECRET_SHA256."""
    unregistered = [secret for secret in _PUBLISHED if not is_publicly_known(secret.value)]
    assert not unregistered, f"published but not registered: {unregistered}"


def test_every_published_secret_also_fails_the_strength_rules() -> None:
    """Defence in depth: even without the registry, none of them would pass as a generated
    secret."""
    accepted = [secret for secret in _PUBLISHED if not generated_secret_problems("x", secret.value)]
    assert not accepted, f"published values that look random: {accepted}"


def test_the_registry_holds_only_sha256_fingerprints() -> None:
    assert KNOWN_PUBLIC_SECRET_SHA256
    for fingerprint in KNOWN_PUBLIC_SECRET_SHA256:
        assert len(fingerprint) == 64
        assert set(fingerprint) <= set("0123456789abcdef")


def test_published_secret_repr_never_shows_the_value() -> None:
    marker = secrets.token_urlsafe(16)
    assert marker not in repr(PublishedSecret("x", "y", marker))


# --- staging/production refuse them, for every secret setting -------------------------------


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_complete_generated_configuration_is_accepted(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", environment)

    settings = PlatformSettings(_env_file=None)

    assert settings.environment.value == environment


@pytest.mark.parametrize("value", _DISTINCT_PUBLISHED, ids=_label)
@pytest.mark.parametrize(
    ("variable", "setting"),
    [
        ("GUILDDESK_SECRET_JWT_SIGNING_KEY", "jwt_signing_key"),
        ("GUILDDESK_SECRET_TOKEN_HASH_PEPPER", "token_hash_pepper"),
    ],
)
def test_production_refuses_every_published_value_as_a_generated_secret(
    monkeypatch: pytest.MonkeyPatch, variable: str, setting: str, value: str
) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv(variable, value)

    text = _refused(monkeypatch)

    assert setting in text or variable in text
    _assert_not_shown(value, text, setting, variable)


@pytest.mark.parametrize("value", _DISTINCT_PUBLISHED, ids=_label)
@pytest.mark.parametrize(
    ("variables", "setting"),
    [
        ({"SMTP_USERNAME": "mailer", "SMTP_PASSWORD": _VALUE}, "smtp_password"),
        (
            {
                "OAUTH_DISCORD_CLIENT_ID": "123456",
                "OAUTH_DISCORD_CLIENT_SECRET": _VALUE,
                "OAUTH_DISCORD_REDIRECT_URI": "https://app.example.com/oauth/discord/callback",
            },
            "oauth_discord_client_secret",
        ),
        ({"S3_ACCESS_KEY": _VALUE, "S3_SECRET_KEY": _STRONG}, "s3_access_key"),
        ({"S3_ACCESS_KEY": _STRONG, "S3_SECRET_KEY": _VALUE}, "s3_secret_key"),
        ({"AI_PROVIDER": "openai", "AI_OPENAI_API_KEY": _VALUE}, "ai_openai_api_key"),
        (
            {"AI_PROVIDER": "anthropic", "AI_ANTHROPIC_API_KEY": _VALUE},
            "ai_anthropic_api_key",
        ),
    ],
)
def test_production_refuses_every_published_value_as_a_third_party_credential(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, object], setting: str, value: str
) -> None:
    _production_env(monkeypatch)
    for name, template in variables.items():
        if template is _VALUE:
            monkeypatch.setenv(name, value)
        elif template is _STRONG:
            monkeypatch.setenv(name, strong_secret())
        else:
            monkeypatch.setenv(name, str(template))

    text = _refused(monkeypatch)

    assert setting in text
    _assert_not_shown(value, text, setting, *variables)


@pytest.mark.parametrize("value", _DISTINCT_PUBLISHED, ids=_label)
def test_production_refuses_every_published_value_as_the_bot_service_secret(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "123456")
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET", value)

    text = _refused(monkeypatch, DiscordIntegrationSettings)

    assert "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET" in text
    _assert_not_shown(value, text, "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET")


@pytest.mark.parametrize(
    "value",
    [value for value in _DISTINCT_PUBLISHED if len(value) >= 16],
    ids=_label,
)
@pytest.mark.parametrize("variable", ["DATABASE_URL", "REDIS_URL", "RABBITMQ_URL"])
def test_production_refuses_every_published_value_as_a_connection_password(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    """Values shorter than 16 characters are already refused by the length rule."""
    _production_env(monkeypatch)
    password = quote(value, safe="")
    url = {
        "DATABASE_URL": f"postgresql+asyncpg://guilddesk_app:{password}@db.internal/g"
        "?ssl=verify-full",
        "REDIS_URL": f"rediss://:{password}@redis.internal:6380/0",
        "RABBITMQ_URL": f"amqps://guilddesk_app:{password}@rabbitmq.internal:5671/",
    }[variable]
    monkeypatch.setenv(variable, url)

    text = _refused(monkeypatch)

    assert variable.lower() in text
    _assert_not_shown(value, text, variable.lower(), variable)
    _assert_not_shown(password, text, variable.lower(), variable)


def test_production_refuses_published_field_encryption_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = [
        secret.value
        for secret in _PUBLISHED
        if "field_encryption_key" in secret.setting.lower()
    ]
    assert keys, "the scan no longer finds published field-encryption keys"
    for key in set(keys):
        _production_env(monkeypatch)
        monkeypatch.setenv("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", key)
        text = _refused(monkeypatch)
        # Valid Fernet keys reach the publicly-known check; malformed ones (for example
        # "x" * 44 in a test) are refused earlier by the format check.
        assert "field_encryption_key" in text or "FIELD_ENCRYPTION_KEY" in text
        _assert_not_shown(key, text, "field_encryption_key", "FIELD_ENCRYPTION_KEY")


# --- weak values that were never published --------------------------------------------------


def _weak_values() -> list[tuple[str, str]]:
    random_part = secrets.token_urlsafe(32)
    return [
        ("too short", secrets.token_urlsafe(16)[:20]),
        ("one character repeated", "k" * 48),
        ("short unit repeated", "Ab3$" * 12),
        ("long run", random_part[:20] + "z" * 8 + random_part[20:]),
        ("few distinct characters", "abcdeabcdeabcdeabcdeabcdeabcdeabcdef"[:36]),
        ("placeholder word", random_part + "-change-me"),
        ("hand-written phrase", f"my-production-{random_part[:24]}"),
        ("whitespace only", " " * 40),
    ]


@pytest.mark.parametrize("label_and_value", _weak_values(), ids=lambda item: item[0])
@pytest.mark.parametrize(
    "variable",
    ["GUILDDESK_SECRET_JWT_SIGNING_KEY", "GUILDDESK_SECRET_TOKEN_HASH_PEPPER"],
)
def test_production_refuses_weak_generated_secrets(
    monkeypatch: pytest.MonkeyPatch, variable: str, label_and_value: tuple[str, str]
) -> None:
    _, value = label_and_value
    _production_env(monkeypatch)
    monkeypatch.setenv(variable, value)

    text = _refused(monkeypatch)

    assert value.strip() == "" or value not in text


@pytest.mark.parametrize("label_and_value", _weak_values(), ids=lambda item: item[0])
def test_production_refuses_a_weak_bot_service_secret(
    monkeypatch: pytest.MonkeyPatch, label_and_value: tuple[str, str]
) -> None:
    _, value = label_and_value
    _production_env(monkeypatch)
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "123456")
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET", value)

    text = _refused(monkeypatch, DiscordIntegrationSettings)

    assert "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET" in text


@pytest.mark.parametrize(
    "key_bytes",
    [bytes(32), b"\x01" * 32, bytes(range(16)) * 2, bytes(range(19)) + bytes(13)],
    ids=["zeros", "one byte", "16 distinct", "19 distinct"],
)
def test_production_refuses_non_random_field_encryption_keys(
    monkeypatch: pytest.MonkeyPatch, key_bytes: bytes
) -> None:
    import base64

    _production_env(monkeypatch)
    monkeypatch.setenv(
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(key_bytes).decode()
    )

    assert "field_encryption_key" in _refused(monkeypatch)


def test_production_requires_the_bot_service_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "123456")

    text = _refused(monkeypatch, DiscordIntegrationSettings)

    assert "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET must be set" in text


def test_production_accepts_a_strong_bot_service_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "123456")
    bot_secret = strong_secret()
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET", bot_secret)

    assert DiscordIntegrationSettings(_env_file=None).bot_service_secret == bot_secret


@pytest.mark.parametrize(
    "generate",
    [
        lambda: secrets.token_urlsafe(32),
        lambda: secrets.token_urlsafe(64),
        lambda: secrets.token_hex(32),
    ],
    ids=["token_urlsafe(32)", "token_urlsafe(64)", "token_hex(32)"],
)
def test_real_generated_secrets_pass_the_rules(generate) -> None:
    """Recommended generators are accepted; the rare base64 draw that spells a marker word
    is the only exception, so a large majority must pass."""
    draws = [generate() for _ in range(2000)]
    refused = [value for value in draws if generated_secret_problems("x", value)]
    assert len(refused) <= 5


def test_real_fernet_keys_pass_the_key_rules() -> None:
    import base64

    for _ in range(2000):
        key = base64.urlsafe_b64decode(Fernet.generate_key())
        assert not key_bytes_problems("field_encryption_key", key)


# --- local and test are unchanged -----------------------------------------------------------


@pytest.mark.parametrize("environment", ["local", "test"])
def test_local_and_test_still_accept_the_documented_example_file(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    """A developer who copies services/platform/.env.example still starts."""
    for name in list(os.environ):
        if name.upper().startswith(("GUILDDESK_", "DATABASE_URL", "REDIS_URL", "RABBITMQ_URL")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENVIRONMENT", environment)
    example = REPOSITORY_ROOT / "services/platform/.env.example"

    settings = DiscordIntegrationSettings(_env_file=example)

    assert settings.environment.value == environment
    assert is_publicly_known(settings.jwt_signing_key.get_secret_value())


@pytest.mark.parametrize("environment", ["local", "test"])
def test_local_and_test_fall_back_to_the_development_bot_secret(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    for name in list(os.environ):
        if name.upper() == "GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET":
            monkeypatch.delenv(name)
    monkeypatch.setenv("ENVIRONMENT", environment)

    settings = DiscordIntegrationSettings(_env_file=None)

    assert is_publicly_known(settings.bot_service_secret)


# --- secrets never appear in reprs or messages ----------------------------------------------


def test_settings_repr_never_shows_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "123456")
    monkeypatch.setenv("GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET", strong_secret())
    settings = DiscordIntegrationSettings(_env_file=None)
    text = f"{settings!r}{settings!s}{settings.model_dump()!r}"

    for value in (
        settings.jwt_signing_key.get_secret_value(),
        settings.token_hash_pepper.get_secret_value(),
        settings.field_encryption_key.get_secret_value(),
        settings.bot_service_secret,
    ):
        assert value not in text, "a settings repr shows a secret"


def test_auth_policy_repr_never_shows_the_pepper() -> None:
    pepper = strong_secret()
    assert pepper not in repr(AuthPolicy(refresh_token_pepper=pepper))


def test_auth_policy_has_no_built_in_pepper() -> None:
    with pytest.raises(TypeError, match="refresh_token_pepper"):
        AuthPolicy()  # type: ignore[call-arg]


def test_messages_never_contain_the_value() -> None:
    for label, value in _weak_values():
        if not value.strip():
            continue
        for message in generated_secret_problems("s", value):
            assert value not in message, label
    for value in _DISTINCT_PUBLISHED:
        for message in [
            *generated_secret_problems("s", value),
            *provided_secret_problems("s", value),
        ]:
            assert value not in message
            assert secret_fingerprint(value) not in message


# --- the bot carries an identical copy -------------------------------------------------------


def test_the_bot_copy_of_the_rules_is_identical() -> None:
    """The bot image does not contain the platform, so it has its own copy."""
    platform_copy = Path(secret_strength.__file__).read_bytes()
    bot_copy = (REPOSITORY_ROOT / "discord_bot/utils/secret_strength.py").read_bytes()
    assert platform_copy == bot_copy, "update discord_bot/utils/secret_strength.py to match"


def test_the_guard_catches_a_newly_added_literal() -> None:
    """Negative control for test_every_published_secret_is_registered_as_publicly_known: a
    new secret-shaped literal is found by the scan and is not in the registry."""
    from tests.published_secrets import secrets_in_config_text, secrets_in_python_text

    new_value = strong_secret()
    python_source = f'ENV = {{"GUILDDESK_SECRET_JWT_SIGNING_KEY": "{new_value}"}}\n'
    workflow_text = f"      GUILDDESK_SECRET_TOKEN_HASH_PEPPER: {new_value}\n"
    compose_text = f"      PLATFORM_SERVICE_SECRET: ${{PLATFORM_SERVICE_SECRET:-{new_value}}}\n"

    for found in (
        secrets_in_python_text("new_test.py", python_source),
        secrets_in_config_text("new-workflow.yml", workflow_text),
        secrets_in_config_text("docker-compose.yml", compose_text),
    ):
        values = [secret.value for secret in found]
        assert len(values) == 1 and values[0] == new_value, "the scan missed the new literal"
        assert not is_publicly_known(new_value)
