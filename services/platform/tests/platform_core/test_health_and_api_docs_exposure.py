"""Public endpoints expose no internals: /health reports names and statuses only, and the
interactive API documentation is off by default in staging/production."""

from __future__ import annotations

import pytest
import structlog
from app.main import app, health_registry
from app.platform_core.api.documentation import api_documentation_options
from app.platform_core.configuration.settings import PlatformSettings
from app.platform_core.observability.health import (
    DependencyCheckResult,
    HealthCheckRegistry,
    HealthStatus,
)
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.production_connections import (
    production_ca_file,
    production_connection_settings,
    strong_secret,
)


@pytest.fixture(autouse=True)
def _production_database_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    # Staging/production require a loadable CA for the database (PGSSLROOTCERT).
    monkeypatch.setenv("PGSSLROOTCERT", production_ca_file())


INTERNAL_DETAIL = (
    "Error 111 connecting to 10.20.30.40:6390. password authentication failed for user app"
)


async def _failing_check() -> DependencyCheckResult:
    return DependencyCheckResult(
        name="cache", status=HealthStatus.UNHEALTHY, detail=INTERNAL_DETAIL
    )


async def _healthy_check() -> DependencyCheckResult:
    return DependencyCheckResult(name="database", status=HealthStatus.HEALTHY)


async def _raising_check() -> DependencyCheckResult:
    raise ConnectionError(INTERNAL_DETAIL)


# --- /health -----------------------------------------------------------------------------------


async def test_the_public_report_carries_names_and_statuses_only() -> None:
    registry = HealthCheckRegistry()
    for check in (_healthy_check, _failing_check, _raising_check):
        registry.register(check)
    with structlog.testing.capture_logs() as logs:
        report = await registry.public_report()
    assert report == {
        "status": "unhealthy",
        "checks": [
            {"name": "database", "status": "healthy"},
            {"name": "cache", "status": "unhealthy"},
            {"name": "unknown", "status": "unhealthy"},
        ],
    }
    assert "10.20.30.40" not in repr(report)
    # Operators still get the detail, in the server log.
    logged = [entry for entry in logs if entry["event"] == "dependency_check_unhealthy"]
    assert [entry["dependency"] for entry in logged] == ["cache", "unknown"]
    assert all(INTERNAL_DETAIL in entry["detail"] for entry in logged)


async def test_a_check_that_raises_makes_readiness_unhealthy_instead_of_failing() -> None:
    registry = HealthCheckRegistry()
    registry.register(_healthy_check)
    registry.register(_raising_check)
    assert await registry.readiness() == HealthStatus.UNHEALTHY


def test_the_health_endpoint_never_returns_failure_details() -> None:
    health_registry.register(_failing_check)
    health_registry.register(_raising_check)
    try:
        response = TestClient(app).get("/health")
    finally:
        health_registry._checks.remove(_failing_check)
        health_registry._checks.remove(_raising_check)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unhealthy"
    assert {"name": "cache", "status": "unhealthy"} in body["checks"]
    assert all(set(check) == {"name", "status"} for check in body["checks"])
    for fragment in ("10.20.30.40", "6390", "password", "Error 111", "ConnectionError"):
        assert fragment not in response.text


def test_readiness_and_liveness_bodies_carry_only_a_status() -> None:
    health_registry.register(_failing_check)
    try:
        ready = TestClient(app).get("/health/ready")
    finally:
        health_registry._checks.remove(_failing_check)
    assert ready.status_code == 503
    assert ready.json() == {"status": "unhealthy"}
    assert TestClient(app).get("/health/live").json() == {"status": "healthy"}


# --- API documentation ---------------------------------------------------------------------------


def _settings(environment: str, **overrides: object) -> PlatformSettings:
    values: dict[str, object] = {
        "environment": environment,
        "GUILDDESK_SECRET_JWT_SIGNING_KEY": strong_secret(),
        "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": strong_secret(),
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }
    if environment in {"staging", "production"}:
        values.update(
            cors_allowed_origins=["https://app.example.com"],
            smtp_host="smtp.example.com",
            smtp_start_tls=True,
            storage_backend="s3",
            s3_bucket="bucket",
            web_app_base_url="https://app.example.com",
            **production_connection_settings(),
        )
    values.update(overrides)
    return PlatformSettings(_env_file=None, **values)  # type: ignore[arg-type]


def _docs_status(settings: PlatformSettings) -> dict[str, int]:
    probe = FastAPI(**api_documentation_options(settings))

    @probe.get("/ping")
    def ping() -> dict[str, str]:
        return {"ok": "yes"}

    client = TestClient(probe)
    return {path: client.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")}


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_api_docs_are_off_by_default_in_staging_and_production(environment: str) -> None:
    settings = _settings(environment)
    assert settings.api_docs_are_enabled is False
    assert _docs_status(settings) == {"/docs": 404, "/redoc": 404, "/openapi.json": 404}


@pytest.mark.parametrize("environment", ["local", "development", "test"])
def test_api_docs_stay_on_in_local_development_and_test(environment: str) -> None:
    settings = _settings(environment)
    assert settings.api_docs_are_enabled is True
    assert _docs_status(settings) == {"/docs": 200, "/redoc": 200, "/openapi.json": 200}


def test_api_docs_setting_overrides_the_default_both_ways() -> None:
    assert _settings("production", api_docs_enabled=True).api_docs_are_enabled is True
    assert _settings("local", api_docs_enabled=False).api_docs_are_enabled is False
    assert _docs_status(_settings("local", api_docs_enabled=False))["/openapi.json"] == 404


def test_the_running_test_app_still_serves_its_schema() -> None:
    # The test suite runs with ENVIRONMENT=test: documentation stays available.
    assert TestClient(app).get("/openapi.json").status_code == 200
