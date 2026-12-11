"""Review findings F1 and F4: field-encryption key checks compare the decoded key bytes and
accept only canonical base64; ENVIRONMENT must be set explicitly.

F1 reproduced the bypass: Python's base64 decoder ignores the unused low bits of the last
character, so one 32-byte key had four spellings in each alphabet. The refusals compared the
text, so three spellings of the publicly known keys started in production. Here every
equivalent spelling is generated and checked.

No test prints a real secret. The only keys used are the documented development key and keys
generated per run. The test key from GitGuardian incident 42871909 is not in this file in any
form: a random stand-in takes its place, and its fingerprint is added to the refused list for
each test, so every refusal path is exercised exactly as for the real entry. A separate test
pins the real list to the fingerprint recorded in the incident document.
Assertion messages are fixed strings, so a failure never echoes a key.
"""

from __future__ import annotations

import base64
import hashlib
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from app.platform_core.configuration import settings as settings_module
from app.platform_core.configuration.settings import PlatformSettings
from app.platform_core.security.encryption import FieldEncryptionService
from cryptography.fernet import Fernet
from pydantic import ValidationError

from tests.production_connections import production_connection_env, strong_secret

PLATFORM_ROOT = Path(__file__).resolve().parents[2]
URLSAFE = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
STANDARD = URLSAFE[:62] + "+/"

DEV_KEY_BYTES = base64.urlsafe_b64decode("MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
# Stand-in for the GitGuardian 42871909 test key (see the module docstring).
DUMMY_KEY_BYTES = os.urandom(32)
INCIDENT_FINGERPRINT = "fd333ce2ab597292eb191c37f59910119d58d213a06e68d07820dafc3a50a640"
INCIDENT_DOC = PLATFORM_ROOT.parents[1] / "docs" / "security" / "gitguardian-incident-42871909.md"
# The application's real list, captured before any test adds the stand-in.
REAL_REFUSED_FINGERPRINTS = settings_module._KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256
# A key whose canonical text contains characters 62 and 63, so alphabet variants exist.


def _random_key_bytes_spelled_differently_in_each_alphabet() -> bytes:
    """Random key bytes (staging/production refuse non-random keys) whose base64 contains
    both '+' and '/', so the standard and URL-safe spellings differ in two characters."""
    while True:
        candidate = os.urandom(32)
        standard = base64.b64encode(candidate).decode()
        if "+" in standard and "/" in standard:
            return candidate


ALPHABET_KEY_BYTES = _random_key_bytes_spelled_differently_in_each_alphabet()

PRODUCTION_ENV = {
    "GUILDDESK_SECRET_JWT_SIGNING_KEY": strong_secret(),
    "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": strong_secret(),
    "CORS_ALLOWED_ORIGINS": '["https://app.example.com"]',
    "WEB_APP_BASE_URL": "https://app.example.com",
    "SMTP_HOST": "smtp.example.com",
    "SMTP_START_TLS": "true",
    "STORAGE_BACKEND": "s3",
    "S3_BUCKET": "guilddesk-production",
    # TLS and real credentials for Postgres, Redis and RabbitMQ (generated per run).
    **production_connection_env(),
}


@pytest.fixture(autouse=True)
def _stand_in_is_refused_like_the_incident_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        settings_module,
        "_KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256",
        frozenset(
            {
                *settings_module._KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256,
                hashlib.sha256(DUMMY_KEY_BYTES).hexdigest(),
            }
        ),
    )


def test_the_refused_test_key_is_the_one_recorded_in_the_incident_document() -> None:
    """Pins the real refusal list to the incident's documented fingerprint (the stand-in
    above only exercises the logic)."""
    assert frozenset({INCIDENT_FINGERPRINT}) == REAL_REFUSED_FINGERPRINTS
    assert INCIDENT_FINGERPRINT in INCIDENT_DOC.read_text()


def _about_the_key(exc: BaseException) -> bool:
    """The refusal concerns the encryption key (format, length, canonical form or blocklist)."""
    text = str(exc)
    return any(
        n in text for n in ("field encryption key", "field_encryption_key", "FIELD_ENCRYPTION_KEY")
    )


def _quiet(exc: BaseException, *secrets: str) -> bool:
    """True if the error text leaks none of the given values (or their decoded forms)."""
    text = f"{exc}{exc!r}"
    return not any(secret and secret in text for secret in secrets)


# --- spellings ----------------------------------------------------------------------------------


def _non_canonical_last_char(canonical: str, alphabet: str) -> list[str]:
    """Spellings that differ only in the unused low 2 bits of the last data character."""
    body = canonical.rstrip("=")
    index = alphabet.index(body[-1])
    base = index & ~0b11
    return [body[:-1] + alphabet[i] + "=" for i in range(base, base + 4) if i != index]


def _alphabet_mixes(canonical_urlsafe: str, sample: int = 64) -> list[str]:
    """Spellings that pick '-'/'+' and '_'/'/' independently per position, without being
    one of the two canonical spellings: every single-position swap, every all-but-one swap
    (the mixes nearest to each canonical spelling), and a seeded random sample of the rest.
    Enumerating all 2**n mixes is not feasible (n can exceed 40), and not needed: the
    canonical rule accepts exactly two strings, so any other mix is refused."""
    positions = [i for i, ch in enumerate(canonical_urlsafe) if ch in "-_"]
    swap = {"-": "+", "_": "/"}

    def flipped(chosen) -> str:
        chars = list(canonical_urlsafe)
        for position in chosen:
            chars[position] = swap[chars[position]]
        return "".join(chars)

    choices = [[p] for p in positions] + [[q for q in positions if q != p] for p in positions]
    rng = random.Random(42)
    for _ in range(sample):
        choices.append([p for p in positions if rng.random() < 0.5])
    full = set(positions)
    return sorted({flipped(c) for c in choices if c and set(c) != full})


def equivalent_spellings(raw: bytes) -> dict[str, list[str]]:
    """Every text a lenient decoder maps to these key bytes, by kind."""
    urlsafe = base64.urlsafe_b64encode(raw).decode()
    standard = base64.b64encode(raw).decode()
    canonical = sorted({urlsafe, standard})
    mixed = (
        [s for s in _alphabet_mixes(urlsafe) if s not in canonical] if len(canonical) > 1 else []
    )
    non_canonical_bits = []
    for spelling in [*canonical, *mixed]:
        alphabet = STANDARD if "+" in spelling or "/" in spelling else URLSAFE
        non_canonical_bits += _non_canonical_last_char(spelling, alphabet)
    return {
        "canonical": canonical,
        "mixed alphabets": mixed,
        "non-canonical last character": sorted(set(non_canonical_bits)),
        "surrounding whitespace": [f" {urlsafe}", f"{urlsafe} ", f"{urlsafe}\n", f"\t{urlsafe}"],
        "internal whitespace": [
            urlsafe[:20] + " " + urlsafe[20:],
            urlsafe[:20] + "\n" + urlsafe[20:],
        ],
        "extra padding": [urlsafe + "=", urlsafe + "=="],
        "missing padding": [urlsafe.rstrip("=")],
    }


def _decodes_leniently_to(spelling: str, raw: bytes) -> bool:
    try:
        return base64.urlsafe_b64decode(spelling.strip().encode() + b"==") == raw
    except Exception:
        return False


def test_the_spelling_generator_covers_the_f1_bypass() -> None:
    for raw in (DEV_KEY_BYTES, DUMMY_KEY_BYTES, ALPHABET_KEY_BYTES):
        spellings = equivalent_spellings(raw)
        assert len(spellings["non-canonical last character"]) >= 3
        for kind in ("canonical", "mixed alphabets", "non-canonical last character"):
            for spelling in spellings[kind]:
                assert _decodes_leniently_to(spelling, raw), kind
    assert len(equivalent_spellings(ALPHABET_KEY_BYTES)["mixed alphabets"]) > 0


def test_the_f1_spellings_are_the_same_fernet_key() -> None:
    """Why the old text comparison was a bypass: Fernet accepts them all as one key."""
    for raw in (DEV_KEY_BYTES, DUMMY_KEY_BYTES):
        canonical = base64.urlsafe_b64encode(raw)
        token = Fernet(canonical).encrypt(b"probe")
        for spelling in equivalent_spellings(raw)["non-canonical last character"]:
            assert Fernet(spelling.encode()).decrypt(token) == b"probe"


# --- F1: settings ----------------------------------------------------------------------------


def _production_settings(
    monkeypatch: pytest.MonkeyPatch, environment: str, key: str
) -> PlatformSettings:
    for name, value in PRODUCTION_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", key)
    return PlatformSettings(_env_file=None)


ALL_ENVIRONMENTS = ["local", "development", "test", "staging", "production"]
PRODUCTION_LIKE = ["staging", "production"]


@pytest.mark.parametrize("environment", PRODUCTION_LIKE)
@pytest.mark.parametrize(
    ("raw", "message"),
    [(DUMMY_KEY_BYTES, "publicly known test key"), (DEV_KEY_BYTES, "documented development key")],
    ids=["test-dummy", "development-key"],
)
def test_f1_regression_no_spelling_of_a_known_key_starts_in_production(
    monkeypatch: pytest.MonkeyPatch, environment: str, raw: bytes, message: str
) -> None:
    """The bypass found in F1, for every equivalent spelling of both known keys."""
    spellings = equivalent_spellings(raw)
    tried = 0
    for kind, values in spellings.items():
        for spelling in values:
            tried += 1
            with pytest.raises(ValidationError) as raised:
                _production_settings(monkeypatch, environment, spelling)
            right_reason = (
                message in str(raised.value)
                if kind == "canonical"
                else _about_the_key(raised.value)
            )
            quiet = _quiet(raised.value, spelling, spelling.strip())
            assert right_reason, f"{kind}: refused for the wrong reason"
            assert quiet, f"{kind}: error leaks the key"
    assert tried >= 10


@pytest.mark.parametrize("environment", ALL_ENVIRONMENTS)
def test_non_canonical_spellings_are_refused_in_every_environment(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    raw = os.urandom(32)
    canonical = base64.urlsafe_b64encode(raw).decode()
    spellings = equivalent_spellings(raw)
    for kind, values in spellings.items():
        if kind == "canonical":
            continue
        for spelling in values:
            with pytest.raises(ValidationError) as raised:
                _production_settings(monkeypatch, environment, spelling)
            right_reason = _about_the_key(raised.value)
            quiet = _quiet(raised.value, spelling, canonical)
            assert right_reason, f"{kind}: refused for the wrong reason"
            assert quiet, f"{kind}: error leaks the key"


@pytest.mark.parametrize("environment", ALL_ENVIRONMENTS)
def test_mixed_alphabet_spellings_are_refused(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    for spelling in equivalent_spellings(ALPHABET_KEY_BYTES)["mixed alphabets"]:
        with pytest.raises(ValidationError, match="canonical"):
            _production_settings(monkeypatch, environment, spelling)


@pytest.mark.parametrize("environment", ["local", "development", "test"])
def test_the_development_key_is_still_allowed_outside_production(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    """Policy unchanged: only staging/production refuse the published development key."""
    key = base64.urlsafe_b64encode(DEV_KEY_BYTES).decode()
    assert _production_settings(monkeypatch, environment, key).environment.value == environment


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "not-a-key",
        "Zm9v",  # too short
        base64.urlsafe_b64encode(b"x" * 31).decode(),  # 31 bytes
        base64.urlsafe_b64encode(b"x" * 33).decode(),  # 33 bytes
        base64.urlsafe_b64encode(b"x" * 32).decode()[:-2] + "é=",  # non-ASCII
        base64.urlsafe_b64encode(b"x" * 32).decode().replace("=", "%"),
    ],
    ids=[
        "empty",
        "space",
        "garbage",
        "short",
        "31-bytes",
        "33-bytes",
        "non-ascii",
        "bad-padding-char",
    ],
)
@pytest.mark.parametrize("environment", ["test", "production"])
def test_malformed_keys_are_refused_without_echoing_them(
    monkeypatch: pytest.MonkeyPatch, value: str, environment: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        _production_settings(monkeypatch, environment, value)
    right_reason = _about_the_key(raised.value)
    quiet = value.strip() == "" or _quiet(raised.value, value)
    assert right_reason, "refused for the wrong reason"
    assert quiet, "error leaks the value"


@pytest.mark.parametrize("environment", ALL_ENVIRONMENTS)
def test_generated_keys_are_accepted_unchanged_and_keep_decrypting(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    """Existing legitimate keys keep working, byte for byte: every key Fernet generates is
    canonical, is accepted as is, and decrypts data encrypted under it before this change."""
    for _ in range(64):
        key = Fernet.generate_key().decode()
        stored = Fernet(key.encode()).encrypt(b"totp-secret")  # data encrypted earlier
        settings = _production_settings(monkeypatch, environment, key)
        loaded = settings.field_encryption_key.get_secret_value()
        unchanged = loaded == key  # the text is not rewritten
        decrypts = FieldEncryptionService(loaded.encode()).decrypt(stored.decode()) == "totp-secret"
        assert unchanged, "the key text was changed"
        assert decrypts, "data encrypted under the key no longer decrypts"


@pytest.mark.parametrize("environment", ALL_ENVIRONMENTS)
def test_both_canonical_alphabets_of_one_key_are_accepted_and_identical(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    """A key stored in the standard alphabet ('+/') is still accepted (Fernet reads it as
    the same key), so no existing deployment has to rewrite its key."""
    urlsafe, standard = (
        base64.urlsafe_b64encode(ALPHABET_KEY_BYTES).decode(),
        base64.b64encode(ALPHABET_KEY_BYTES).decode(),
    )
    assert urlsafe != standard
    token = Fernet(urlsafe.encode()).encrypt(b"x")
    for spelling in (urlsafe, standard):
        loaded = _production_settings(monkeypatch, environment, spelling).field_encryption_key
        assert (
            FieldEncryptionService(loaded.get_secret_value().encode()).decrypt(token.decode())
            == "x"
        )


def test_no_fingerprint_or_decoded_bytes_appear_in_refusals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = [hashlib.sha256(raw).hexdigest() for raw in (DEV_KEY_BYTES, DUMMY_KEY_BYTES)]
    for raw in (DEV_KEY_BYTES, DUMMY_KEY_BYTES):
        spelling = base64.urlsafe_b64encode(raw).decode()
        with pytest.raises(ValidationError) as raised:
            _production_settings(monkeypatch, "production", spelling)
        text = f"{raised.value}{raised.value!r}"
        assert not any(f[:12] in text for f in fingerprints), "fingerprint in error"
        assert repr(raw) not in text and raw.hex() not in text, "decoded bytes in error"


# --- F4: ENVIRONMENT is required --------------------------------------------------------------


def _strip_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper() == "ENVIRONMENT":
            monkeypatch.delenv(name)


def test_missing_environment_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    _strip_environment(monkeypatch)
    for name, value in PRODUCTION_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(ValidationError) as raised:
        PlatformSettings(_env_file=None)
    assert "environment" in str(raised.value)
    assert "missing" in str(raised.value).lower()


def test_missing_environment_can_no_longer_hide_a_known_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The F4 bypass: with ENVIRONMENT unset, settings used to start as 'local' and skip every
    staging/production check, including both key refusals."""
    _strip_environment(monkeypatch)
    for name, value in PRODUCTION_ENV.items():
        monkeypatch.setenv(name, value)
    for raw in (DUMMY_KEY_BYTES, DEV_KEY_BYTES):
        monkeypatch.setenv(
            "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(raw).decode()
        )
        with pytest.raises(ValidationError, match="environment"):
            PlatformSettings(_env_file=None)


@pytest.mark.parametrize(
    "value",
    ["", " ", "Production", "PRODUCTION", "prod", " production", "production ", "live", "dev"],
)
def test_invalid_environment_values_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises(ValidationError, match="environment"):
        _production_settings(monkeypatch, value, Fernet.generate_key().decode())


@pytest.mark.parametrize("environment", ALL_ENVIRONMENTS)
def test_every_valid_environment_must_be_named_and_is_honoured(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    settings = _production_settings(monkeypatch, environment, Fernet.generate_key().decode())
    assert settings.environment.value == environment


def test_an_env_file_without_environment_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _strip_environment(monkeypatch)
    env_file = tmp_path / ".env"
    # PGSSLROOTCERT is read by asyncpg from the process environment, never from .env.
    lines = [f"{k}={v}" for k, v in PRODUCTION_ENV.items() if k != "PGSSLROOTCERT"]
    lines.append(f"GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY={Fernet.generate_key().decode()}")
    for name in ("DATABASE_URL", "REDIS_URL"):
        if name not in PRODUCTION_ENV:  # production needs the TLS URLs PRODUCTION_ENV carries
            lines.append(f"{name}={os.environ[name]}")
        monkeypatch.delenv(name)
    for name in list(PRODUCTION_ENV) + ["GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PGSSLROOTCERT", PRODUCTION_ENV["PGSSLROOTCERT"])
    env_file.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValidationError, match="environment"):
        PlatformSettings(_env_file=env_file)
    env_file.write_text("\n".join([*lines, "ENVIRONMENT=production"]) + "\n")
    assert PlatformSettings(_env_file=env_file).environment.value == "production"


def test_integration_settings_inherit_the_requirement(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.discord_integration.settings import DiscordIntegrationSettings

    _strip_environment(monkeypatch)
    with pytest.raises(ValidationError, match="environment"):
        DiscordIntegrationSettings(_env_file=None)


# --- F4: every startup path, as a real process -----------------------------------------------

ENTRY_POINTS = {
    "api (app.main, what uvicorn imports)": [sys.executable, "-c", "import app.main"],
    "migrations (alembic)": [sys.executable, "-m", "alembic", "current"],
    "session cleanup CLI": [sys.executable, "-m", "app.identity.cleanup_sessions"],
    "PKCE verification script": [sys.executable, "-m", "app.identity.verify_oauth_pkce", "discord"],
}


def _child_env(**overrides: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() != "ENVIRONMENT"}
    env.update(PRODUCTION_ENV)
    env["GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    for name, value in overrides.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    env["PYTHONPATH"] = str(PLATFORM_ROOT)
    return env


@pytest.mark.parametrize("entry_point", list(ENTRY_POINTS))
def test_every_entry_point_refuses_to_start_without_environment(entry_point: str) -> None:
    assert not (PLATFORM_ROOT / ".env").exists(), "a local .env would mask this test"
    result = subprocess.run(
        ENTRY_POINTS[entry_point],
        cwd=PLATFORM_ROOT,
        env=_child_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = result.stderr + result.stdout
    env = _child_env()
    refused = result.returncode != 0
    names_it = "environment" in output
    leaked = any(
        env[name] in output
        for name in ("GUILDDESK_SECRET_JWT_SIGNING_KEY", "GUILDDESK_SECRET_TOKEN_HASH_PEPPER")
    )
    assert refused, f"{entry_point} started without ENVIRONMENT"
    assert names_it, f"{entry_point} did not say why"
    assert not leaked, f"{entry_point} printed a secret"


@pytest.mark.parametrize("entry_point", list(ENTRY_POINTS))
# Child processes cannot see the stand-in's injected fingerprint, so this runs with the
# documented development key: same refusal path, in each real entry point. The incident key's
# refusal is covered in-process above, in every spelling.
@pytest.mark.parametrize("raw", [DEV_KEY_BYTES], ids=["development-key"])
def test_every_entry_point_refuses_a_known_key_in_production_in_any_spelling(
    entry_point: str, raw: bytes
) -> None:
    canonical = base64.urlsafe_b64encode(raw).decode()
    for spelling in [canonical, *equivalent_spellings(raw)["non-canonical last character"][:1]]:
        result = subprocess.run(
            ENTRY_POINTS[entry_point],
            cwd=PLATFORM_ROOT,
            env=_child_env(
                ENVIRONMENT="production", GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY=spelling
            ),
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = result.stderr + result.stdout
        refused = result.returncode != 0
        right_reason = any(
            n in output
            for n in ("field encryption key", "field_encryption_key", "FIELD_ENCRYPTION_KEY")
        )
        printed = spelling in output
        assert refused, f"{entry_point} started with a known key"
        assert right_reason, f"{entry_point} refused for another reason"
        assert not printed, f"{entry_point} printed the key"


def test_validation_errors_never_echo_configuration_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pydantic includes rejected input in its errors unless hidden; before this change a
    malformed key appeared in the startup error. No key, secret or setting value may."""
    key = Fernet.generate_key().decode()
    malformed = key[:-2] + "X="  # one character off: refused as non-canonical or invalid
    cases = [
        ("ENVIRONMENT", None, key),
        ("ENVIRONMENT", "prod", key),
        ("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", malformed, malformed),
    ]
    for name, value, *_ in cases:
        for env_name, env_value in PRODUCTION_ENV.items():
            monkeypatch.setenv(env_name, env_value)
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", key)
        if value is None:
            _strip_environment(monkeypatch)
        else:
            monkeypatch.setenv(name, value)
        with pytest.raises(ValidationError) as raised:
            PlatformSettings(_env_file=None)
        values = [key, malformed, *PRODUCTION_ENV.values()]
        leaked = [v for v in values if len(v) > 8 and v in f"{raised.value}{raised.value!r}"]
        assert leaked == [], f"{name}: the error echoes {len(leaked)} configuration value(s)"


@pytest.mark.parametrize(
    "variables",
    [
        {"ENVIRONMENT": "production", "environment": "local"},
        {"environment": "local", "ENVIRONMENT": "production"},
        {"ENVIRONMENT": "staging", "Environment": "test"},
    ],
)
def test_conflicting_environment_spellings_refuse_to_start(variables: dict[str, str]) -> None:
    """Found in the adversarial review of F4: with ENVIRONMENT=production and
    environment=local both set, settings started as "local", skipping every check."""
    env = _child_env()
    env.update(variables)
    probe = (
        "from app.platform_core.configuration.settings import PlatformSettings as P\n"
        "try:\n    P(_env_file=None); print('STARTED')\n"
        "except Exception as e:\n    print('refused', 'more than once' in str(e))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], cwd=PLATFORM_ROOT, env=env, capture_output=True, text=True
    )
    assert result.stdout.strip() == "refused True", "conflicting ENVIRONMENT values were accepted"


def test_the_same_environment_in_two_spellings_is_accepted() -> None:
    env = _child_env(ENVIRONMENT="production")
    env["environment"] = "production"
    probe = (
        "from app.platform_core.configuration.settings import PlatformSettings as P\n"
        "print(P(_env_file=None).environment.value)"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], cwd=PLATFORM_ROOT, env=env, capture_output=True, text=True
    )
    assert result.stdout.strip() == "production"


@pytest.mark.parametrize(
    "text",
    ["ENVIRONMENT=production\nenvironment=local\n", "environment=local\nENVIRONMENT=production\n"],
)
def test_conflicting_environment_spellings_in_one_env_file_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    """Found in the adversarial review of F4: one .env file with both spellings started as
    "local" (and skipped every staging/production check)."""
    _strip_environment(monkeypatch)
    for name, value in PRODUCTION_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(DUMMY_KEY_BYTES).decode()
    )
    env_file = tmp_path / ".env"
    env_file.write_text(text)
    with pytest.raises(ValueError, match="more than once"):
        PlatformSettings(_env_file=env_file)


def test_a_process_variable_may_still_override_the_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The legitimate override pattern stays allowed: .env says local, the deployment says
    production, and production (with all its checks) applies."""
    _strip_environment(monkeypatch)
    for name, value in PRODUCTION_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("ENVIRONMENT", "production")
    env_file = tmp_path / ".env"
    env_file.write_text("ENVIRONMENT=local\n")
    assert PlatformSettings(_env_file=env_file).environment.value == "production"
    monkeypatch.setenv(
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(DUMMY_KEY_BYTES).decode()
    )
    with pytest.raises(ValidationError, match="publicly known test key"):
        PlatformSettings(_env_file=env_file)
