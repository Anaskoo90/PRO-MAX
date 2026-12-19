"""Records unexpected 500s for the owners' System status (see application/ops.py).

Kept from the request: the method, the route *template* (/organizations/{org_id}/tickets/{ticket_id},
never the filled-in path or the query), the organization when the route names one, the error's
type and the correlation id that ties it to the log line. Nothing a user sent is stored.
"""

from __future__ import annotations

import uuid

from fastapi import Request

from app.platform_core.logging.correlation import get_correlation_id
from app.platform_core.shared_kernel.types import OrgId


def _org_of(request: Request) -> OrgId | None:
    raw = (request.scope.get("path_params") or {}).get("org_id")
    try:
        return OrgId(uuid.UUID(str(raw))) if raw else None
    except ValueError:
        return None


def _route_of(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", None) or "(no matching route)"


def server_error_recorder(ops_monitor):
    async def record(request: Request, exc: BaseException) -> None:
        kind = type(exc)
        await ops_monitor.record_server_error(
            org_id=_org_of(request), method=request.method, route=_route_of(request),
            error_type=f"{kind.__module__}.{kind.__qualname__}", correlation_id=get_correlation_id(),
        )

    return record
