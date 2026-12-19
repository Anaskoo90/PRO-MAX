"""Support pipeline status for managers: GET /organizations/{org_id}/ops/status."""

from __future__ import annotations

from datetime import datetime

from fastapi import Depends
from pydantic import BaseModel

from app.platform_core.api.path_ids import path_uuid
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.security.token import TokenClaims
from app.ticket_system.presentation import deps

router = versioned_router(version="v1", tags=["ops"])


class OpsStatusResponse(BaseModel):
    bot_last_seen_at: datetime | None
    bot_ok: bool | None  # None: no bot has contacted this organization yet
    replies_waiting: int
    oldest_waiting_since: datetime | None
    replies_failed_last_day: int
    open_alerts: dict[str, datetime]
    server_errors_last_day: int  # unexpected 500s in this organization's requests


@router.get("/organizations/{org_id}/ops/status", response_model=DataResponse[OpsStatusResponse])
async def ops_status(
    org_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service=Depends(deps.get_ops_monitor_service),
) -> DataResponse[OpsStatusResponse]:
    """Is the Discord bot alive, and are replies reaching Discord? Managers (organization:update)."""
    parsed = path_uuid(org_id)
    if parsed != claims.org_id:
        raise ForbiddenError("Path organization does not match the authenticated user's organization")
    s = await service.status(org_id=parsed, actor_user_id=claims.subject_user_id)
    return DataResponse(data=OpsStatusResponse(
        bot_last_seen_at=s.bot_last_seen_at, bot_ok=s.bot_ok, replies_waiting=s.replies_waiting,
        oldest_waiting_since=s.oldest_waiting_since, replies_failed_last_day=s.replies_failed_last_day,
        open_alerts=s.open_alerts, server_errors_last_day=s.server_errors_last_day,
    ))
