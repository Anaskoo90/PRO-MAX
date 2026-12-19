"""Link tasks to orders and tickets.

Adding or removing a link needs the right to manage the task; the target must exist in
the task's organization and be visible to the person linking it (checked through the
ticket system with their own permissions). Reading a target's tasks returns only tasks
the reader can view.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.tasks.application.authorization_helpers import TaskAuthorization
from app.tasks.application.ports import OrgPermissionCheckerPort, ProjectContextPort
from app.tasks.domain.audit import TasksAuditEventCategory, TasksAuditLogRecord
from app.tasks.domain.exceptions import TaskNotFoundError
from app.tasks.domain.links import MAX_LINKS_PER_TASK, InvalidTaskLinkError, LinkKind, TaskLink, TaskLinkNotFoundError


class LinkTargetResolver(Protocol):
    async def describe(self, *, org_id: OrgId, actor_user_id: UserId, kind: str, target_id: UUID) -> str | None:
        """A short title for the target if it exists in `org_id` and the actor can see it; else None."""
        ...


@dataclass(frozen=True, slots=True)
class TaskLinkDTO:
    id: UUID
    task_id: UUID
    kind: str
    target_id: UUID
    title: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class LinkedTaskDTO:
    link_id: UUID
    task_id: UUID
    project_id: UUID
    title: str
    status: str
    priority: str


class TaskLinkService:
    def __init__(self, *, uow_factory, permission_checker: OrgPermissionCheckerPort, project_context: ProjectContextPort,
                 resolver: LinkTargetResolver | None = None) -> None:
        self._uow_factory = uow_factory
        self._authorization = TaskAuthorization(permission_checker=permission_checker, project_context=project_context)
        self._resolver = resolver

    def set_resolver(self, resolver: LinkTargetResolver) -> None:
        self._resolver = resolver

    async def _task(self, uow, task_id, org_id):
        task = await uow.tasks.get_by_id(task_id)
        if task is None or task.org_id != org_id or task.deleted_at is not None:
            raise TaskNotFoundError(task_id)
        return task

    async def _describe(self, org_id, actor, kind, target_id) -> str | None:
        if self._resolver is None:
            return None
        return await self._resolver.describe(org_id=org_id, actor_user_id=actor, kind=kind, target_id=target_id)

    async def list_links(self, *, task_id: EntityId, org_id: OrgId, actor_user_id: UserId) -> list[TaskLinkDTO]:
        async with self._uow_factory() as uow:
            task = await self._task(uow, task_id, org_id)
            await self._authorization.assert_can_view(project_id=task.project_id, org_id=org_id, user_id=actor_user_id)
            links = await uow.task_links.list_for_task(task_id)
        return [TaskLinkDTO(id=l.id, task_id=l.task_id, kind=l.kind.value, target_id=l.target_id,
                            title=await self._describe(org_id, actor_user_id, l.kind.value, l.target_id),
                            created_at=l.created_at) for l in links]

    async def add_link(self, *, task_id: EntityId, org_id: OrgId, actor_user_id: UserId, kind: str,
                       target_id: UUID) -> TaskLinkDTO:
        link = TaskLink.create(task_id=task_id, org_id=org_id, kind=kind, target_id=target_id,
                               created_by_user_id=actor_user_id)
        # The task and the right to change it first, so someone outside learns nothing else.
        async with self._uow_factory() as uow:
            task = await self._task(uow, task_id, org_id)
            await self._authorization.assert_can_manage(project_id=task.project_id, org_id=org_id, user_id=actor_user_id)
        title = await self._describe(org_id, actor_user_id, link.kind.value, target_id)
        if title is None:
            raise InvalidTaskLinkError(f"No {link.kind.value} with that id in this organization")
        async with self._uow_factory() as uow:
            task = await self._task(uow, task_id, org_id)
            await self._authorization.assert_can_manage(project_id=task.project_id, org_id=org_id, user_id=actor_user_id)
            existing = await uow.task_links.list_for_task(task_id)
            if any(l.kind == link.kind and l.target_id == target_id for l in existing):
                raise InvalidTaskLinkError("This task is already linked to it")
            if len(existing) >= MAX_LINKS_PER_TASK:
                raise InvalidTaskLinkError(f"A task can have at most {MAX_LINKS_PER_TASK} links")
            await uow.task_links.add(link)
            await uow.audit_logs.add(TasksAuditLogRecord.create(
                org_id=org_id, category=TasksAuditEventCategory.RELATIONSHIP_CHANGE, action="task_linked",
                actor_user_id=actor_user_id, resource_type="task", resource_id=str(task_id),
                metadata={"kind": link.kind.value, "target_id": str(target_id)},
            ))
            await uow.commit()
        return TaskLinkDTO(id=link.id, task_id=task_id, kind=link.kind.value, target_id=target_id, title=title,
                           created_at=link.created_at)

    async def remove_link(self, *, link_id: EntityId, org_id: OrgId, actor_user_id: UserId) -> None:
        async with self._uow_factory() as uow:
            link = await uow.task_links.get_by_id(link_id)
            if link is None or link.org_id != org_id:
                raise TaskLinkNotFoundError(link_id)
            task = await self._task(uow, link.task_id, org_id)
            await self._authorization.assert_can_manage(project_id=task.project_id, org_id=org_id, user_id=actor_user_id)
            await uow.task_links.delete(link_id)
            await uow.audit_logs.add(TasksAuditLogRecord.create(
                org_id=org_id, category=TasksAuditEventCategory.RELATIONSHIP_CHANGE, action="task_unlinked",
                actor_user_id=actor_user_id, resource_type="task", resource_id=str(link.task_id),
                metadata={"kind": link.kind.value, "target_id": str(link.target_id)},
            ))
            await uow.commit()

    async def tasks_for_target(self, *, org_id: OrgId, actor_user_id: UserId, kind: str,
                               target_id: UUID) -> list[LinkedTaskDTO]:
        try:
            LinkKind(kind)
        except ValueError as exc:
            raise InvalidTaskLinkError("kind must be order or ticket") from exc
        result = []
        async with self._uow_factory() as uow:
            for link in await uow.task_links.list_for_target(org_id, kind, target_id):
                task = await uow.tasks.get_by_id(link.task_id)
                if task is None or task.deleted_at is not None or task.is_archived:
                    continue
                if not await self._authorization.can_view(project_id=task.project_id, org_id=org_id,
                                                          user_id=actor_user_id):
                    continue
                result.append(LinkedTaskDTO(link_id=link.id, task_id=task.id, project_id=task.project_id,
                                            title=task.title, status=task.status.value, priority=task.priority.value))
        return result
