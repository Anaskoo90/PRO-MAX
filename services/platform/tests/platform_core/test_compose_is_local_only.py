"""The Docker Compose file is a local development runtime: nothing it publishes is reachable
from other machines, and it says plainly that it is not a production configuration."""

from __future__ import annotations

import pathlib
import re

_COMPOSE = pathlib.Path(__file__).resolve().parents[4] / "infrastructure/docker/docker-compose.yml"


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


def test_services_run_as_local_and_credentials_are_overridable() -> None:
    text = _COMPOSE.read_text(encoding="utf-8")
    assert re.findall(r"^\s+ENVIRONMENT: (\S+)$", text, re.M) == ["local", "local"]
    variables = ("POSTGRES_PASSWORD", "RABBITMQ_USER", "RABBITMQ_PASSWORD", "MINIO_ROOT_PASSWORD")
    for variable in variables:
        assert "${" + variable + ":-" in text
