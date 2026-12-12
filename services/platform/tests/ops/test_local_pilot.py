"""infrastructure/pilot: the generated pilot configuration passes the staging startup checks.

The real stack (Docker, TLS between services) is exercised by .github/workflows/pilot.yml;
these tests cover what can be checked without Docker: the secrets and certificates pilot-init
writes, that app-env.sh turns them into settings the API accepts as staging, the field-key
checker copy, the public-URL rules, and the Compose file's exposure rules.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography import x509

REPO = Path(__file__).resolve().parents[4]
PILOT = REPO / "infrastructure" / "pilot"
SCRIPTS = PILOT / "scripts"
PLATFORM = REPO / "services" / "platform"
DOC = REPO / "docs" / "security" / "gitguardian-incident-42871909.md"

COMPOSE_STATIC_ENV = {
    "SERVICE_NAME": "guilddesk-platform",
    "API_VERSION": "v1",
    "AUTH_COOKIE_SECURE": "true",
    "TRUSTED_PROXY_CIDRS": '["172.29.53.10/32", "172.29.53.11/32"]',
    "SMTP_HOST": "mailpit",
    "SMTP_PORT": "1025",
    "SMTP_START_TLS": "true",
    "SMTP_FROM_ADDRESS": "no-reply@guilddesk.pilot",
    "STORAGE_BACKEND": "s3",
    "S3_ENDPOINT_URL": "https://minio:9000",
    "S3_REGION": "us-east-1",
    "S3_BUCKET": "guilddesk",
    "AI_PROVIDER": "disabled",
    "DISCORD_APPLICATION_ID": "123456789012345678",
}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"pilot_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pilot_root(tmp_path, monkeypatch) -> Path:
    init = _load("init_pilot")
    # Not root in tests: keep ownership as is and pretend the API user is us.
    monkeypatch.setattr(init.os, "chown", lambda *a, **k: None)
    monkeypatch.setattr(init, "_app_user", lambda: (os.getuid(), os.getgid()))
    root = tmp_path / "pilot"
    root.mkdir()
    monkeypatch.setattr(init, "ROOT", root)
    assert init.main() == 0
    (root / "public" / "url").write_text("https://pilot.example.test")
    return root


def _app_env(root: Path, code: str) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ["PATH"], "HOME": str(root), "PILOT_ROOT": str(root)}
    env.update(COMPOSE_STATIC_ENV)
    return subprocess.run(
        ["sh", str(SCRIPTS / "app-env.sh"), sys.executable, "-c", code],
        cwd=PLATFORM,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_generated_configuration_starts_as_staging(pilot_root):
    result = _app_env(
        pilot_root,
        "from app.platform_core.configuration.settings import PlatformSettings\n"
        "from app.discord_integration.settings import DiscordIntegrationSettings\n"
        "s = PlatformSettings(); DiscordIntegrationSettings()\n"
        "print(s.environment.value, s.web_app_base_url, s.cors_allowed_origins)",
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "staging https://pilot.example.test/ ['https://pilot.example.test']" in result.stdout


def test_generated_field_key_passes_the_incident_checker(pilot_root):
    program = (SCRIPTS / "field_key_check.py").read_text().replace("sys.argv[1]", "'env'")
    result = _app_env(pilot_root, program)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "OK"


def test_wrapper_refuses_a_non_https_public_address(pilot_root):
    (pilot_root / "public" / "url").write_text("http://pilot.example.test")
    result = _app_env(pilot_root, "print('started')")
    assert result.returncode != 0
    assert "started" not in result.stdout


def test_secrets_are_distinct_random_and_never_printed(pilot_root, capsys):
    values = [p.read_text() for p in (pilot_root / "app").iterdir()]
    assert len(set(values)) == len(values)
    assert all(len(v) >= 32 for v in values)
    assert (pilot_root / "app" / "discord_bot_service_secret").read_text() == (
        pilot_root / "bot" / "service_secret"
    ).read_text()
    assert (pilot_root / "app" / "redis_password").read_text() in (
        pilot_root / "redis" / "redis.conf"
    ).read_text()
    assert (pilot_root / "app" / "rabbitmq_password").read_text() in (
        pilot_root / "rabbitmq" / "rabbitmq.conf"
    ).read_text()
    for value in values:
        assert value not in capsys.readouterr().out


def test_certificates_chain_to_the_ca_and_name_each_service(pilot_root):
    ca = x509.load_pem_x509_certificate((pilot_root / "ca" / "ca.crt").read_bytes())
    assert not any(p.name.endswith(".key") for p in (pilot_root / "ca").iterdir())
    leaves = {
        "postgres": pilot_root / "postgres" / "server.crt",
        "redis": pilot_root / "redis" / "server.crt",
        "rabbitmq": pilot_root / "rabbitmq" / "server.crt",
        "mailpit": pilot_root / "mailpit" / "server.crt",
        "minio": pilot_root / "minio" / "certs" / "public.crt",
    }
    for service, path in leaves.items():
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        cert.verify_directly_issued_by(ca)
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert service in names.get_values_for_type(x509.DNSName)
    for key in [
        pilot_root / "postgres" / "server.key",
        pilot_root / "redis" / "server.key",
        pilot_root / "rabbitmq" / "server.key",
        pilot_root / "minio" / "certs" / "private.key",
    ]:
        assert key.stat().st_mode & 0o077 == 0


def test_plain_text_is_closed_in_service_configs(pilot_root):
    assert "port 0\n" in (pilot_root / "redis" / "redis.conf").read_text()
    assert "listeners.tcp = none" in (pilot_root / "rabbitmq" / "rabbitmq.conf").read_text()
    hba = (pilot_root / "postgres" / "pg_hba.conf").read_text().splitlines()
    assert all(line.startswith(("local ", "hostssl ")) for line in hba)


def test_second_run_changes_nothing_and_a_partial_volume_is_refused(pilot_root, monkeypatch):
    init = _load("init_pilot")
    before = (pilot_root / "app" / "jwt_signing_key").read_text()
    monkeypatch.setattr(init, "ROOT", pilot_root)
    assert init.main() == 0
    assert (pilot_root / "app" / "jwt_signing_key").read_text() == before

    partial = pilot_root.parent / "partial"
    (partial / "ca").mkdir(parents=True)
    monkeypatch.setattr(init, "ROOT", partial)
    assert init.main() == 1


def test_checker_copy_matches_the_documented_program():
    documented = re.search(r"```\npython3 -c '(.*?)' MODE\n```", DOC.read_text(), re.S).group(1)
    copy = (SCRIPTS / "field_key_check.py").read_text()
    code = "\n".join(line for line in copy.splitlines() if not line.startswith("#"))
    assert code.strip() == documented.strip()


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("https://quiet-river-1234.trycloudflare.com", True),
        ("https://pilot.example.test/", True),
        ("http://quiet-river-1234.trycloudflare.com", False),
        ("https://pilot.example.test/path", False),
        ("https://pilot.example.test:8443", False),
        ("https://user@pilot.example.test", False),
        ("https://", False),
    ],
)
def test_public_address_rules(value, ok):
    tunnel = _load("tunnel_url")
    if ok:
        assert tunnel._origin(value).startswith("https://")
    else:
        with pytest.raises(ValueError):
            tunnel._origin(value)


def test_compose_exposes_only_the_local_mailbox_and_hides_the_token():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((PILOT / "compose.yml").read_text())
    published = {
        name: service["ports"]
        for name, service in compose["services"].items()
        if "ports" in service
    }
    assert published == {"mailpit": ["127.0.0.1:8025:8025"]}
    bot = compose["services"]["discord-bot"]
    assert "env_file" not in bot and "DISCORD_BOT_TOKEN" not in bot.get("environment", {})
    assert compose["secrets"]["bot_token"] == {"file": "./bot-token.txt"}
    networks = compose["services"]["web"]["networks"]["pilot"]["ipv4_address"]
    assert networks.endswith(".10")
    text = (PILOT / "compose.yml").read_text()
    assert "PASSWORD:" not in text and "SECRET_KEY:" not in text


def test_owner_files_are_ignored_by_git():
    for name in ("pilot.env", "bot-token.txt"):
        result = subprocess.run(
            ["git", "check-ignore", "-q", str(PILOT / name)], cwd=REPO, check=False
        )
        assert result.returncode == 0, name
