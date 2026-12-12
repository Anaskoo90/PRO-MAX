"""Task comments: GET/POST /tasks/{task_id}/comments, PATCH/DELETE /task-comments/{comment_id}."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Response

from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.security.token import TokenClaims
from app.tasks.application.task_comments import TaskCommentDTO, TaskCommentService
from app.tasks.presentation import deps
from app.tasks.presentation.schemas import CreateTaskCommentRequest, TaskCommentResponse, UpdateTaskCommentRequest

router = versioned_router(version="v1", tags=["tasks"])


def _to_response(dto: TaskCommentDTO) -> TaskCommentResponse:
    return TaskCommentResponse(
        id=dto.id, task_id=dto.task_id, author_user_id=dto.author_user_id, body=dto.body,
        created_at=dto.created_at, edited_at=dto.edited_at, is_deleted=dto.is_deleted,
    )


@router.get("/tasks/{task_id}/comments", response_model=DataResponse[list[TaskCommentResponse]])
async def list_task_comments(
    task_id: UUID,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: TaskCommentService = Depends(deps.get_task_comment_service),
) -> DataResponse[list[TaskCommentResponse]]:
    comments = await service.list_comments(task_id=task_id, org_id=claims.org_id, user_id=claims.subject_user_id)
    return DataResponse(data=[_to_response(c) for c in comments])


@router.post("/tasks/{task_id}/comments", response_model=DataResponse[TaskCommentResponse], status_code=201)
async def add_task_comment(
    task_id: UUID,
    request: CreateTaskCommentRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: TaskCommentService = Depends(deps.get_task_comment_service),
) -> DataResponse[TaskCommentResponse]:
    comment = await service.add_comment(
        task_id=task_id, org_id=claims.org_id, author_user_id=claims.subject_user_id, body=request.body,
        mentioned_user_ids=request.mentioned_user_ids,
    )
    return DataResponse(data=_to_response(comment))


@router.patch("/task-comments/{comment_id}", response_model=DataResponse[TaskCommentResponse])
async def edit_task_comment(
    comment_id: UUID,
    request: UpdateTaskCommentRequest,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: TaskCommentService = Depends(deps.get_task_comment_service),
) -> DataResponse[TaskCommentResponse]:
    comment = await service.edit_comment(
        comment_id=comment_id, org_id=claims.org_id, actor_user_id=claims.subject_user_id, body=request.body
    )
    return DataResponse(data=_to_response(comment))


@router.delete("/task-comments/{comment_id}", status_code=204)
async def delete_task_comment(
    comment_id: UUID,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: TaskCommentService = Depends(deps.get_task_comment_service),
) -> Response:
    await service.delete_comment(comment_id=comment_id, org_id=claims.org_id, actor_user_id=claims.subject_user_id)
    return Response(status_code=204)
