"""scripts/ops/backup.sh and restore-verify.sh against real PostgreSQL.

Backs up the test database, restores it into a fresh database, and checks that verification
passes, that a non-empty target is refused, and that a tampered dump is caught. Skipped when the
PostgreSQL client tools are missing, older than the server, or the role cannot create databases.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

REPO = Path(__file__).resolve().parents[4]
OPS = REPO / "scripts" / "ops"
SOURCE = os.environ.get("GUILDDESK_TEST_DATABASE_URL", "").replace("+asyncpg", "")


def _with_db(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{name}"))


def _psql(url: str, sql: str) -> subprocess.CompletedProcess:
    return subprocess.run(["psql", url, "-XAtq", "-c", sql], capture_output=True, text=True)


def _major(version_output: str) -> int:
    return int(re.search(r"(\d+)\.\d+", version_output).group(1))


@pytest.fixture
def target_db():
    if not SOURCE or not shutil.which("pg_dump") or not shutil.which("pg_restore"):
        pytest.skip("PostgreSQL client tools or GUILDDESK_TEST_DATABASE_URL not available")
    server = _psql(SOURCE, "SHOW server_version")
    if server.returncode != 0:
        pytest.skip("test database not reachable")
    client = subprocess.run(["pg_dump", "--version"], capture_output=True, text=True).stdout
    if _major(client) < _major(server.stdout):
        pytest.skip("pg_dump is older than the server")
    name = f"guilddesk_restore_{uuid.uuid4().hex[:8]}"
    created = _psql(SOURCE, f'CREATE DATABASE "{name}"')
    if created.returncode != 0:
        pytest.skip("this role cannot create databases")
    try:
        yield _with_db(SOURCE, name)
    finally:
        _psql(SOURCE, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _run(script: str, *args: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(OPS / script), *args], capture_output=True, text=True, env={**os.environ, **env}
    )


@pytest.mark.parametrize("via_psql", ["0", "1"], ids=["pg_restore", "psql-for-older-servers"])
def test_backup_then_restore_verifies_revision_tables_and_row_counts(tmp_path, target_db, via_psql) -> None:
    backup = _run("backup.sh", str(tmp_path), env={"BACKUP_DATABASE_URL": SOURCE})
    assert backup.returncode == 0, backup.stderr
    dump = next(tmp_path.glob("guilddesk-*.dump"))
    assert (tmp_path / f"{dump.name}.sha256").exists()
    assert (tmp_path / f"{dump.name}.manifest").read_text().startswith("revision=")
    assert oct(dump.stat().st_mode & 0o777) == "0o600"  # personal data: owner-only

    verify = _run(
        "restore-verify.sh", str(dump), env={"TARGET_DATABASE_URL": target_db, "SOURCE_DATABASE_URL": SOURCE}
    )

    assert verify.returncode == 0, verify.stderr
    assert "checksum ok" in verify.stdout
    assert "manifest ok" in verify.stdout
    assert "verified: revision and row counts" in verify.stdout
    printed = backup.stdout + backup.stderr + verify.stdout + verify.stderr
    secret = urlsplit(SOURCE).password or "\0"
    assert SOURCE not in printed and target_db not in printed  # no connection string is echoed
    assert f":{secret}@" not in printed


def test_restore_refuses_a_target_that_already_has_tables(tmp_path, target_db) -> None:
    assert _run("backup.sh", str(tmp_path), env={"BACKUP_DATABASE_URL": SOURCE}).returncode == 0
    dump = next(tmp_path.glob("guilddesk-*.dump"))
    _psql(target_db, "CREATE TABLE keep_me (id int)")

    verify = _run("restore-verify.sh", str(dump), env={"TARGET_DATABASE_URL": target_db})

    assert verify.returncode == 2
    assert "refusing" in verify.stderr
    assert _psql(target_db, "SELECT count(*) FROM keep_me").stdout.strip() == "0"


def test_a_tampered_dump_fails_the_checksum(tmp_path, target_db) -> None:
    assert _run("backup.sh", str(tmp_path), env={"BACKUP_DATABASE_URL": SOURCE}).returncode == 0
    dump = next(tmp_path.glob("guilddesk-*.dump"))
    with dump.open("ab") as handle:
        handle.write(b"tampered")

    verify = _run("restore-verify.sh", str(dump), env={"TARGET_DATABASE_URL": target_db})

    assert verify.returncode != 0
    assert "restore ok" not in verify.stdout


def test_restore_refuses_a_dump_without_its_sidecars_unless_told(tmp_path, target_db) -> None:
    assert _run("backup.sh", str(tmp_path), env={"BACKUP_DATABASE_URL": SOURCE}).returncode == 0
    dump = next(tmp_path.glob("guilddesk-*.dump"))
    (tmp_path / f"{dump.name}.manifest").unlink()

    refused = _run("restore-verify.sh", str(dump), env={"TARGET_DATABASE_URL": target_db})

    assert refused.returncode == 3
    assert "no .manifest" in refused.stderr
    allowed = _run("restore-verify.sh", str(dump), env={"TARGET_DATABASE_URL": target_db, "ALLOW_UNVERIFIED": "1"})
    assert allowed.returncode == 0, allowed.stderr


def _pg_env(url: str) -> subprocess.CompletedProcess:
    script = f'source "{OPS / "_pg_env.sh"}" && pg_env_from_url "$URL" && echo "mode=${{PGSSLMODE:-unset}} host=$PGHOST"'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**os.environ, "URL": url})


def test_the_url_helper_keeps_tls_and_socket_settings_and_refuses_the_rest() -> None:
    kept = _pg_env("postgresql+asyncpg://u:p@db.internal:5432/app?ssl=verify-full")
    assert kept.returncode == 0 and "mode=verify-full host=db.internal" in kept.stdout
    socket = _pg_env("postgresql://u:p@/app?host=/var/run/postgresql")
    assert socket.returncode == 0 and "host=/var/run/postgresql" in socket.stdout
    refused = _pg_env("postgresql://u:p@db.internal/app?sslrootcert=/etc/ca.pem")
    assert refused.returncode != 0 and "unsupported URL parameters: sslrootcert" in refused.stderr
    assert "p@" not in refused.stdout + refused.stderr  # the password is never printed
