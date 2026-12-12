"""Task comments: list, add (with @mentions), edit, delete.

Who may do what:
- read and add: anyone who can view the task's project (active project members, or users
  with the task:read permission), in the task's own organization;
- edit: the author only;
- delete: the author, or anyone who can manage the project's tasks.
A task in another organization is "not found" (404), never "forbidden", so its existence is
not revealed.

Notifications (in-app, after the comment is committed, best effort): everyone mentioned,
plus the task's assignees, except the author. A mention must be an active project member.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.platform_core.logging.logger import get_logger
from app.platform_core.notifications.dispatcher import (
    NoProviderRegisteredError,
    NotificationChannel,
    NotificationDispatcher,
    NotificationRequest,
)
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.tasks.application.authorization_helpers import TaskAuthorization
from app.tasks.application.ports import OrgPermissionCheckerPort, ProjectContextPort, UserDirectoryPort
from app.tasks.domain.audit import TasksAuditEventCategory, TasksAuditLogRecord
from app.tasks.domain.comments import (
    MAX_MENTIONS,
    InvalidTaskCommentError,
    TaskComment,
    TaskCommentNotEditableError,
    TaskCommentNotFoundError,
)
from app.tasks.domain.exceptions import TaskNotFoundError

_logger = get_logger(__name__)
_PREVIEW = 140


@dataclass(frozen=True, slots=True)
class TaskCommentDTO:
    id: UUID
    task_id: UUID
    author_user_id: UUID
    body: str
    created_at: datetime
    edited_at: datetime | None
    is_deleted: bool


def _to_dto(comment: TaskComment) -> TaskCommentDTO:
    return TaskCommentDTO(
        id=comment.id, task_id=comment.task_id, author_user_id=comment.author_user_id, body=comment.body,
        created_at=comment.created_at, edited_at=comment.edited_at, is_deleted=comment.is_deleted,
    )


class TaskCommentService:
    def __init__(
        self, *, uow_factory, permission_checker: OrgPermissionCheckerPort, project_context: ProjectContextPort,
        notification_dispatcher: NotificationDispatcher | None = None, user_directory: UserDirectoryPort | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorization = TaskAuthorization(permission_checker=permission_checker, project_context=project_context)
        self._project_context = project_context
        self._notification_dispatcher = notification_dispatcher
        self._user_directory = user_directory

    async def _load_task(self, uow, *, task_id: EntityId, org_id: OrgId):
        task = await uow.tasks.get_by_id(task_id)
        if task is None or task.org_id != org_id or task.deleted_at is not None:
            raise TaskNotFoundError(task_id)
        return task

    async def _assert_can_view(self, uow, *, task_id: EntityId, org_id: OrgId, user_id: UserId):
        task = await self._load_task(uow, task_id=task_id, org_id=org_id)
        await self._authorization.assert_can_view(project_id=task.project_id, org_id=org_id, user_id=user_id)
        return task

    async def list_comments(self, *, task_id: EntityId, org_id: OrgId, user_id: UserId) -> list[TaskCommentDTO]:
        async with self._uow_factory() as uow:
            await self._assert_can_view(uow, task_id=task_id, org_id=org_id, user_id=user_id)
            return [_to_dto(c) for c in await uow.task_comments.list_for_task(task_id)]

    async def add_comment(
        self, *, task_id: EntityId, org_id: OrgId, author_user_id: UserId, body: str,
        mentioned_user_ids: list[UUID] | None = None,
    ) -> TaskCommentDTO:
        mentions = list(dict.fromkeys(mentioned_user_ids or []))
        if len(mentions) > MAX_MENTIONS:
            raise InvalidTaskCommentError(f"A comment can mention at most {MAX_MENTIONS} people")
        async with self._uow_factory() as uow:
            task = await self._assert_can_view(uow, task_id=task_id, org_id=org_id, user_id=author_user_id)
            for user_id in mentions:
                member = await self._project_context.get_member(project_id=task.project_id, user_id=user_id)
                if member is None or member.status != "active":
                    raise InvalidTaskCommentError("Only active members of this project can be mentioned")
            comment = TaskComment.create(task_id=task_id, org_id=org_id, author_user_id=author_user_id, body=body)
            await uow.task_comments.add(comment)
            await uow.audit_logs.add(
                TasksAuditLogRecord.create(
                    org_id=org_id, category=TasksAuditEventCategory.TASK_CHANGE, action="task_comment_added",
                    actor_user_id=author_user_id, resource_type="task", resource_id=str(task_id),
                    metadata={"comment_id": str(comment.id), "mentions": len(mentions)},
                )
            )
            assignees = [a.user_id for a in await uow.task_assignments.list_for_task(task_id)]
            await uow.commit()
            task_title = task.title

        await self._notify(
            org_id=org_id, author_user_id=author_user_id, task_id=task_id, task_title=task_title,
            mentioned=mentions, assignees=assignees, body=comment.body,
        )
        return _to_dto(comment)

    async def edit_comment(
        self, *, comment_id: EntityId, org_id: OrgId, actor_user_id: UserId, body: str
    ) -> TaskCommentDTO:
        async with self._uow_factory() as uow:
            comment = await uow.task_comments.get_by_id(comment_id)
            if comment is None or comment.org_id != org_id:
                raise TaskCommentNotFoundError(comment_id)
            await self._assert_can_view(uow, task_id=comment.task_id, org_id=org_id, user_id=actor_user_id)
            comment.edit(actor_user_id=actor_user_id, body=body)
            await uow.task_comments.update(comment)
            await uow.audit_logs.add(
                TasksAuditLogRecord.create(
                    org_id=org_id, category=TasksAuditEventCategory.TASK_CHANGE, action="task_comment_edited",
                    actor_user_id=actor_user_id, resource_type="task", resource_id=str(comment.task_id),
                    metadata={"comment_id": str(comment.id)},
                )
            )
            await uow.commit()
            return _to_dto(comment)

    async def delete_comment(self, *, comment_id: EntityId, org_id: OrgId, actor_user_id: UserId) -> None:
        async with self._uow_factory() as uow:
            comment = await uow.task_comments.get_by_id(comment_id)
            if comment is None or comment.org_id != org_id:
                raise TaskCommentNotFoundError(comment_id)
            task = await self._assert_can_view(uow, task_id=comment.task_id, org_id=org_id, user_id=actor_user_id)
            if comment.is_deleted:
                return
            if comment.author_user_id != actor_user_id and not await self._authorization.can_manage(
                project_id=task.project_id, org_id=org_id, user_id=actor_user_id
            ):
                raise TaskCommentNotEditableError("Only the author or a project manager can delete a comment")
            comment.delete()
            await uow.task_comments.update(comment)
            await uow.audit_logs.add(
                TasksAuditLogRecord.create(
                    org_id=org_id, category=TasksAuditEventCategory.TASK_CHANGE, action="task_comment_deleted",
                    actor_user_id=actor_user_id, resource_type="task", resource_id=str(comment.task_id),
                    metadata={"comment_id": str(comment.id)},
                )
            )
            await uow.commit()

    async def _notify(
        self, *, org_id: OrgId, author_user_id: UserId, task_id: EntityId, task_title: str,
        mentioned: list[UUID], assignees: list[UUID], body: str,
    ) -> None:
        if self._notification_dispatcher is None or self._user_directory is None:
            return
        author = await self._user_directory.get_by_id(user_id=author_user_id)
        author_name = (author.display_name or "Someone") if author else "Someone"
        preview = body if len(body) <= _PREVIEW else body[: _PREVIEW - 1] + "…"
        recipients: dict[UUID, bool] = {}
        for user_id in mentioned:
            recipients[user_id] = True
        for user_id in assignees:
            recipients.setdefault(user_id, False)
        recipients.pop(author_user_id, None)
        for user_id, was_mentioned in recipients.items():
            user = await self._user_directory.get_by_id(user_id=user_id)
            if user is None or user.org_id != org_id:
                continue
            subject = (
                f"{author_name} mentioned you on '{task_title}'"
                if was_mentioned
                else f"{author_name} commented on '{task_title}'"
            )
            try:
                await self._notification_dispatcher.dispatch(
                    NotificationRequest(
                        org_id=org_id, channel=NotificationChannel.IN_APP, recipient=user.email,
                        recipient_user_id=user.id, subject=subject, body=preview, in_app_body=preview,
                        metadata={"task_id": str(task_id), "kind": "task_comment"},
                    )
                )
            except NoProviderRegisteredError:
                await _logger.awarning("task_comment_notify_skipped_no_provider", user_id=str(user_id))
            except Exception:  # noqa: BLE001 - a failed notification never undoes the comment
                await _logger.aexception("task_comment_notify_failed", user_id=str(user_id))
