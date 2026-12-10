"""Alembic receives the database URL exactly, whatever URL-encoded characters its password
contains, and never prints the password when something fails.

Alembic's config is a ConfigParser with %-interpolation, so alembic/env.py stores the URL
with "%" doubled; reading the option back undoes it.
"""

from __future__ import annotations

import os
import pathlib
import secrets
import subprocess
import sys
from urllib.parse import quote

import pytest
import sqlalchemy.ext.asyncio
from alembic import command
from alembic.config import Config
from app.platform_core.configuration.settings import get_settings
from sqlalchemy.engine import make_url

_PLATFORM_ROOT = pathlib.Path(__file__).resolve().parents[2]

# Characters that must be URL-encoded in a password: "@" -> %40, "%" -> %25, ":" -> %3A,
# "/" -> %2F, "#" -> %23, "?" -> %3F; plus a run that looks like ConfigParser
# interpolation. Assembled at run time with a random part, so no fixed password-shaped
# value lives in the repository.
_ENCODED_CHARACTERS = ("@", "%", ":", "/", "#", "?")
_INTERPOLATION_LOOKALIKE = "%" + "(x)s"
_SPECIAL_PART = "".join(_ENCODED_CHARACTERS) + _INTERPOLATION_LOOKALIKE
_RAW_PASSWORD = "-".join((secrets.token_hex(4), _SPECIAL_PART, secrets.token_hex(8)))
_ENCODED_PASSWORD = quote(_RAW_PASSWORD, safe="")


def test_the_encoded_password_contains_the_characters_that_used_to_break_alembic() -> None:
    for encoded in ("%40", "%25", "%3A", "%2F", "%23", "%3F", "%25%28x%29s"):
        assert encoded in _ENCODED_PASSWORD


class _Captured(Exception):
    pass


@pytest.fixture
def database_url(monkeypatch: pytest.MonkeyPatch):
    url = f"postgresql+asyncpg://guilddesk_app:{_ENCODED_PASSWORD}@127.0.0.1:1/guilddesk"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    yield str(get_settings().database_url)
    get_settings.cache_clear()


def test_alembic_hands_sqlalchemy_the_exact_url(
    monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    seen: dict[str, str] = {}

    def capture(configuration, prefix="", **kwargs):
        seen["url"] = configuration[f"{prefix}url"]
        raise _Captured

    # alembic/env.py imports async_engine_from_config when Alembic executes it, so this
    # replaces the engine factory for that run only.
    monkeypatch.setattr(sqlalchemy.ext.asyncio, "async_engine_from_config", capture)
    with pytest.raises(_Captured):
        command.current(Config(_PLATFORM_ROOT / "alembic.ini"))
    assert seen["url"] == database_url
    assert make_url(seen["url"]).password == _RAW_PASSWORD


def test_offline_mode_reads_the_same_exact_url(
    monkeypatch: pytest.MonkeyPatch, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = Config(_PLATFORM_ROOT / "alembic.ini")
    command.upgrade(config, "0001", sql=True)
    assert config.get_main_option("sqlalchemy.url") == database_url
    output = capsys.readouterr()
    for secret in (_RAW_PASSWORD, _ENCODED_PASSWORD):
        assert secret not in output.out + output.err


def test_a_failing_migration_run_does_not_print_the_password(database_url: str) -> None:
    # A real `alembic upgrade head` against a port nothing listens on: it must fail on the
    # connection, not on the URL, and neither the encoded nor the decoded password may
    # appear in what it prints.
    environment = {**os.environ, "DATABASE_URL": database_url, "PYTHONPATH": str(_PLATFORM_ROOT)}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=_PLATFORM_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "interpolation" not in output
    assert "Connect call failed" in output or "ConnectionRefusedError" in output
    for secret in (_RAW_PASSWORD, _ENCODED_PASSWORD, _SPECIAL_PART, quote(_SPECIAL_PART, safe="")):
        assert secret not in output
