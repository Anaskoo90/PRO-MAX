"""The Docker Compose file is a local development runtime: nothing it publishes is reachable
from other machines, it says plainly that it is not a production configuration, and its
RabbitMQ has no committed credentials and no guest account."""

from __future__ import annotations

import os
import pathlib
import re
import secrets
import shutil
import subprocess

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[4]
_COMPOSE = _REPO / "infrastructure/docker/docker-compose.yml"
_LOCAL_RABBITMQ_USER = "guilddesk_local"


def _published_ports(text: str) -> list[str]:
    ports: list[str] = []
    in_ports = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "ports:":
            in_ports = True
            continue
        if in_ports and stripped.startswith("- "):
            ports.append(stripped[2:].strip().strip("\"'"))
            continue
        in_ports = False
    return ports


def test_every_published_port_is_bound_to_localhost() -> None:
    ports = _published_ports(_COMPOSE.read_text(encoding="utf-8"))
    assert len(ports) >= 9  # postgres, redis, rabbitmq x2, mailpit x2, minio x2, api
    exposed = [port for port in ports if not port.startswith("127.0.0.1:")]
    assert exposed == [], f"published on every interface: {exposed}"


def test_the_backing_services_are_among_the_bound_ports() -> None:
    ports = _published_ports(_COMPOSE.read_text(encoding="utf-8"))
    for container_port in ("5432", "6379", "5672", "15672"):
        assert f"127.0.0.1:{container_port}:{container_port}" in ports


def test_the_file_says_it_is_not_a_production_configuration() -> None:
    header = _COMPOSE.read_text(encoding="utf-8").splitlines()[0]
    assert "LOCAL DEVELOPMENT ONLY" in header
    assert "NOT A PRODUCTION DEPLOYMENT CONFIGURATION" in header


def test_services_run_as_local_and_postgres_and_minio_keep_overridable_defaults() -> None:
    text = _COMPOSE.read_text(encoding="utf-8")
    assert re.findall(r"^\s+ENVIRONMENT: (\S+)$", text, re.M) == ["local", "local"]
    for variable in ("POSTGRES_PASSWORD", "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
        assert "${" + variable + ":-" in text


# --- RabbitMQ: no guest account, no committed password ------------------------------------------


def _code_lines() -> list[str]:
    lines = _COMPOSE.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if not line.strip().startswith("#")]


def test_compose_never_names_the_guest_account() -> None:
    assert [line for line in _code_lines() if "guest" in line.lower()] == []


def test_rabbitmq_creates_and_the_api_uses_the_dedicated_local_user() -> None:
    text = "\n".join(_code_lines())
    assert re.findall(r"RABBITMQ_DEFAULT_USER: (\S+)", text) == [_LOCAL_RABBITMQ_USER]
    users = re.findall(r"RABBITMQ_URL: amqp://([^:@]+):", text)
    assert users == [_LOCAL_RABBITMQ_USER]


def test_the_rabbitmq_password_is_required_and_has_no_committed_fallback() -> None:
    text = "\n".join(_code_lines())
    references = re.findall(r"\$\{RABBITMQ_PASSWORD([^}]*)\}", text)
    assert len(references) == 2  # the broker's password and the API's URL
    assert all(ref.startswith(":?") for ref in references), references
    assert "RABBITMQ_DEFAULT_PASS: ${RABBITMQ_PASSWORD:?" in text


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=_REPO, capture_output=True, text=True, check=False)


def test_the_local_env_file_can_never_be_committed() -> None:
    if shutil.which("git") is None or _git("rev-parse", "--git-dir").returncode != 0:
        pytest.skip("not a git checkout")
    assert _git("check-ignore", "-q", "infrastructure/docker/.env").returncode == 0
    assert _git("check-ignore", "-q", "infrastructure/docker/.env.example").returncode == 1
    example = (_REPO / "infrastructure/docker/.env.example").read_text(encoding="utf-8")
    assert re.findall(r"^RABBITMQ_PASSWORD=(.*)$", example, re.M) == [""]


def _compose_config(tmp_path: pathlib.Path, env_file_text: str) -> subprocess.CompletedProcess[str]:
    """`docker compose config` with only the given .env content: no inherited variables."""
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not installed")
    env_file = tmp_path / "compose.env"
    env_file.write_text(env_file_text, encoding="ascii")
    environment = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    return subprocess.run(
        ["docker", "compose", "-f", str(_COMPOSE), "--env-file", str(env_file), "config"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize("env_file_text", ["", "RABBITMQ_PASSWORD=\n"])
def test_compose_refuses_to_start_without_the_rabbitmq_password(
    tmp_path: pathlib.Path, env_file_text: str
) -> None:
    result = _compose_config(tmp_path, env_file_text)
    assert result.returncode != 0
    assert "required variable RABBITMQ_PASSWORD is missing a value" in result.stderr
    assert "infrastructure/docker/.env" in result.stderr
    assert result.stdout == ""


def test_with_the_password_set_neither_the_broker_nor_the_api_uses_guest(
    tmp_path: pathlib.Path,
) -> None:
    password = secrets.token_hex(32)
    result = _compose_config(tmp_path, f"RABBITMQ_PASSWORD={password}\n")
    assert result.returncode == 0, result.stderr
    rendered = result.stdout
    assert "guest" not in rendered.lower()
    assert f"RABBITMQ_DEFAULT_USER: {_LOCAL_RABBITMQ_USER}" in rendered
    assert f"RABBITMQ_DEFAULT_PASS: {password}" in rendered
    urls = set(re.findall(r"RABBITMQ_URL: (\S+)", rendered))
    assert urls == {f"amqp://{_LOCAL_RABBITMQ_USER}:{password}@rabbitmq:5672/"}
