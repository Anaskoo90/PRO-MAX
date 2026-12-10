"""
Health / Readiness / Liveness Checks — semantics kept precisely distinct
(Architecture Review Extension §9):

- Liveness: is the process itself alive? No dependency checks — a failing
  liveness check means "restart this process."
- Readiness: can this process currently serve traffic? Checks dependencies
  (DB, Redis, RabbitMQ) — a failing readiness check means "stop routing
  traffic here, but don't restart."
- Health: a human/dashboard-facing superset of readiness with per-dependency
  status, not used by the orchestrator for routing decisions.

The /health endpoint is public, so its response carries each dependency's name and
status only. A check's ``detail`` (typically an exception message naming hosts and
ports) is written to the server log instead (``dependency_check_unhealthy``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Awaitable, Callable

from app.platform_core.logging.logger import get_logger

_logger = get_logger("app.platform_core.observability.health")


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


@dataclass(frozen=True, slots=True)
class DependencyCheckResult:
    name: str
    status: HealthStatus
    detail: str | None = None


DependencyCheck = Callable[[], Awaitable[DependencyCheckResult]]


class HealthCheckRegistry:
    def __init__(self) -> None:
        self._checks: list[DependencyCheck] = []

    def register(self, check: DependencyCheck) -> None:
        self._checks.append(check)

    async def liveness(self) -> HealthStatus:
        """No dependency checks by design — see module docstring."""
        return HealthStatus.HEALTHY

    async def readiness(self) -> HealthStatus:
        return _overall(await self.health_report())

    async def health_report(self) -> list[DependencyCheckResult]:
        """Every check's full result, detail included: for server-side use only."""
        results = [await _run(check) for check in self._checks]
        for result in results:
            if result.status != HealthStatus.HEALTHY:
                await _logger.awarning(
                    "dependency_check_unhealthy",
                    dependency=result.name,
                    status=result.status.value,
                    detail=result.detail,
                )
        return results

    async def public_report(self) -> dict[str, object]:
        """What the public /health endpoint returns: overall status, then each
        dependency's name and status. Never the detail."""
        results = await self.health_report()
        return {
            "status": _overall(results).value,
            "checks": [{"name": r.name, "status": r.status.value} for r in results],
        }


async def _run(check: DependencyCheck) -> DependencyCheckResult:
    # A check that raises instead of returning a result is unhealthy, not a 500 whose
    # error page or log line the caller cannot interpret.
    try:
        return await check()
    except Exception as exc:  # noqa: BLE001 - any failure of a check is "unhealthy"
        source = getattr(check, "__qualname__", None) or repr(check)
        return DependencyCheckResult(
            name="unknown",
            status=HealthStatus.UNHEALTHY,
            detail=f"check {source} raised {type(exc).__name__}: {exc}",
        )


def _overall(results: list[DependencyCheckResult]) -> HealthStatus:
    if any(r.status == HealthStatus.UNHEALTHY for r in results):
        return HealthStatus.UNHEALTHY
    if any(r.status == HealthStatus.DEGRADED for r in results):
        return HealthStatus.DEGRADED
    return HealthStatus.HEALTHY
