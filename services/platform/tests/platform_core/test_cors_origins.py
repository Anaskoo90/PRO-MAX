"""Browser-origin list shared by CORS and cookie-mode CSRF checks (platform_core/api/cors.py)."""

from __future__ import annotations

import pytest
from app.platform_core.api.cors import browser_origins, cors_middleware_options
from app.platform_core.configuration.profiles import EnvironmentProfile

DEV_ENVIRONMENTS = [
    EnvironmentProfile.LOCAL,
    EnvironmentProfile.DEVELOPMENT,
    EnvironmentProfile.TEST,
]
PROD_ENVIRONMENTS = [EnvironmentProfile.STAGING, EnvironmentProfile.PRODUCTION]


@pytest.mark.parametrize("environment", DEV_ENVIRONMENTS)
def test_a_loopback_origin_is_also_allowed_under_its_other_loopback_names_in_development(
    environment,
) -> None:
    assert browser_origins(configured=["http://localhost:5173"], environment=environment) == (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://[::1]:5173",
    )
    assert "http://localhost:5173" in browser_origins(
        configured=["http://127.0.0.1:5173/"], environment=environment
    )


@pytest.mark.parametrize("environment", PROD_ENVIRONMENTS)
def test_staging_and_production_get_exactly_the_configured_origins(environment) -> None:
    assert browser_origins(
        configured=["https://localhost:5173", "https://app.example.com"], environment=environment
    ) == (
        "https://localhost:5173",
        "https://app.example.com",
    )


@pytest.mark.parametrize(
    "origin",
    [
        "https://app.example.com",
        "http://192.168.1.10:5173",
        "http://localhost.evil.example:5173",
        "http://127.0.0.2:5173",
    ],
)
def test_non_loopback_origins_never_gain_aliases(origin) -> None:
    assert browser_origins(configured=[origin], environment=EnvironmentProfile.LOCAL) == (origin,)


def test_aliases_keep_scheme_and_port_and_never_widen_them() -> None:
    origins = browser_origins(
        configured=["http://localhost:5173"], environment=EnvironmentProfile.LOCAL
    )
    assert "http://localhost:5174" not in origins
    assert "https://localhost:5173" not in origins
    assert "http://localhost" not in origins


def test_origins_are_normalized_and_deduplicated() -> None:
    assert browser_origins(
        configured=["HTTP://LocalHost:5173/", "http://127.0.0.1:5173"],
        environment=EnvironmentProfile.LOCAL,
    ) == ("http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173")


def test_no_configured_origin_means_no_cors_middleware() -> None:
    assert cors_middleware_options(configured=[], environment=EnvironmentProfile.LOCAL) is None


def test_cors_options_never_use_a_wildcard_origin() -> None:
    options = cors_middleware_options(
        configured=["http://localhost:5173"], environment=EnvironmentProfile.LOCAL
    )
    assert options is not None
    assert "*" not in options["allow_origins"]
    assert options["allow_credentials"] is True
