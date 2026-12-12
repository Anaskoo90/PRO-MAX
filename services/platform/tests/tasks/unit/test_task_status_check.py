"""TaskLifecycleService.check_status_change: the side-effect-free check Boards runs before
moving a card, so a move the workflow rejects changes nothing."""

import pytest

from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.shared_kernel.types import EntityId, OrgId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.tasks.application.ports import ProjectMemberSummary, ProjectSummary
from app.tasks.application.task_lifecycle import TaskLifecycleService
from app.tasks.domain.entities import Task
from app.tasks.domain.exceptions import InvalidTaskStatusTransitionError, TaskNotFoundError
from app.tasks.domain.workflow import TaskStatus
from tests.tasks.unit.fakes import AllowAllPermissionChecker, FakeProjectContext, FakeTasksUnitOfWork


@pytest.fixture
def setup():
    org_id, project_id = OrgId(new_uuid7()), EntityId(new_uuid7())
    uow = FakeTasksUnitOfWork()
    project_context = FakeProjectContext(
        project=ProjectSummary(id=project_id, org_id=org_id, workspace_id=new_uuid7(), status="active"),
        members=[ProjectMemberSummary(user_id=new_uuid7(), role="owner", status="active")],
    )
    service = TaskLifecycleService(
        uow_factory=lambda: uow, dispatcher=EventDispatcher(),
        permission_checker=AllowAllPermissionChecker(), project_context=project_context,
    )
    task = Task.create(project_id=project_id, org_id=org_id, title="Demo")
    uow.tasks.tasks[task.id] = task
    return service, task


@pytest.mark.asyncio
async def test_allowed_and_same_status_pass(setup) -> None:
    service, task = setup
    await service.check_status_change(task_id=task.id, status=TaskStatus.TODO)
    await service.check_status_change(task_id=task.id, status=task.status)


@pytest.mark.asyncio
async def test_rejected_transition_raises_and_changes_nothing(setup) -> None:
    service, task = setup
    before = task.status
    with pytest.raises(InvalidTaskStatusTransitionError):
        await service.check_status_change(task_id=task.id, status=TaskStatus.DONE)
    assert task.status == before


@pytest.mark.asyncio
async def test_unknown_task_raises(setup) -> None:
    service, _ = setup
    with pytest.raises(TaskNotFoundError):
        await service.check_status_change(task_id=EntityId(new_uuid7()), status=TaskStatus.TODO)
