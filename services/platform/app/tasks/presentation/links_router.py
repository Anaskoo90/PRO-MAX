"""Task links to orders and tickets."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import Depends, Response
from pydantic import BaseModel

from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.security.token import TokenClaims
from app.tasks.application.task_links import TaskLinkService
from app.tasks.presentation import deps

router = versioned_router(version="v1", tags=["tasks"])


class AddLinkRequest(BaseModel):
    kind: Literal["order", "ticket"]
    target_id: UUID


class TaskLinkResponse(BaseModel):
    id: UUID
    task_id: UUID
    kind: str
    target_id: UUID
    title: str | None
    created_at: datetime


class LinkedTaskResponse(BaseModel):
    link_id: UUID
    task_id: UUID
    project_id: UUID
    title: str
    status: str
    priority: str


@router.get("/tasks/{task_id}/links", response_model=DataResponse[list[TaskLinkResponse]])
async def list_links(task_id: UUID, claims: TokenClaims = Depends(deps.get_current_user_claims),
                     service: TaskLinkService = Depends(deps.get_task_link_service)):
    links = await service.list_links(task_id=task_id, org_id=claims.org_id, actor_user_id=claims.subject_user_id)
    return DataResponse(data=[TaskLinkResponse(id=l.id, task_id=l.task_id, kind=l.kind, target_id=l.target_id,
                                               title=l.title, created_at=l.created_at) for l in links])


@router.post("/tasks/{task_id}/links", response_model=DataResponse[TaskLinkResponse], status_code=201)
async def add_link(task_id: UUID, request: AddLinkRequest, claims: TokenClaims = Depends(deps.get_current_user_claims),
                   service: TaskLinkService = Depends(deps.get_task_link_service)):
    l = await service.add_link(task_id=task_id, org_id=claims.org_id, actor_user_id=claims.subject_user_id,
                               kind=request.kind, target_id=request.target_id)
    return DataResponse(data=TaskLinkResponse(id=l.id, task_id=l.task_id, kind=l.kind, target_id=l.target_id,
                                              title=l.title, created_at=l.created_at))


@router.delete("/task-links/{link_id}", status_code=204)
async def remove_link(link_id: UUID, claims: TokenClaims = Depends(deps.get_current_user_claims),
                      service: TaskLinkService = Depends(deps.get_task_link_service)) -> Response:
    await service.remove_link(link_id=link_id, org_id=claims.org_id, actor_user_id=claims.subject_user_id)
    return Response(status_code=204)


@router.get("/linked-tasks", response_model=DataResponse[list[LinkedTaskResponse]])
async def linked_tasks(kind: Literal["order", "ticket"], target_id: UUID,
                       claims: TokenClaims = Depends(deps.get_current_user_claims),
                       service: TaskLinkService = Depends(deps.get_task_link_service)):
    tasks = await service.tasks_for_target(org_id=claims.org_id, actor_user_id=claims.subject_user_id, kind=kind,
                                           target_id=target_id)
    return DataResponse(data=[LinkedTaskResponse(link_id=t.link_id, task_id=t.task_id, project_id=t.project_id,
                                                 title=t.title, status=t.status, priority=t.priority) for t in tasks])
