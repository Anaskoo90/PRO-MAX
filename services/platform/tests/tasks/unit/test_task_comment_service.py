"""TaskCommentService: who may read, add, edit and delete comments; mentions; notifications."""

import uuid

import pytest

from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError
from app.platform_core.notifications.dispatcher import NotificationDispatcher
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.tasks.application.ports import ProjectMemberSummary, ProjectSummary, UserSummary
from app.tasks.application.task_comments import TaskCommentService
from app.tasks.domain.comments import (
    InvalidTaskCommentError,
    TaskCommentNotEditableError,
    TaskCommentNotFoundError,
)
from app.tasks.domain.entities import Task, TaskAssignment
from app.tasks.domain.exceptions import InsufficientTaskPermissionError, TaskNotFoundError
from tests.tasks.unit.fakes import (
    DenyAllPermissionChecker,
    FakeProjectContext,
    FakeTasksUnitOfWork,
    FakeUserDirectory,
)


class RecordingRecorder:
    def __init__(self) -> None:
        self.requests = []

    async def begin(self, request):
        self.requests.append(request)
        return uuid.uuid4()

    async def mark_delivered(self, notification_id) -> None:
        return None

    async def mark_failed(self, notification_id, *, failure_type: str) -> None:
        return None


@pytest.fixture
def world():
    org_id, project_id = OrgId(new_uuid7()), EntityId(new_uuid7())
    owner, mate, viewer, outsider = (UserId(new_uuid7()) for _ in range(4))
    uow = FakeTasksUnitOfWork()
    project_context = FakeProjectContext(
        project=ProjectSummary(id=project_id, org_id=org_id, workspace_id=new_uuid7(), status="active"),
        members=[
            ProjectMemberSummary(user_id=owner, role="owner", status="active"),
            ProjectMemberSummary(user_id=mate, role="contributor", status="active"),
            ProjectMemberSummary(user_id=viewer, role="viewer", status="active"),
        ],
    )
    users = {
        u: UserSummary(id=u, org_id=org_id, email=f"{name}@example.com", display_name=name.title())
        for u, name in ((owner, "owner"), (mate, "mate"), (viewer, "viewer"))
    }
    recorder = RecordingRecorder()
    service = TaskCommentService(
        uow_factory=lambda: uow, permission_checker=DenyAllPermissionChecker(), project_context=project_context,
        notification_dispatcher=NotificationDispatcher(delivery_recorder=recorder),
        user_directory=FakeUserDirectory(users),
    )
    task = Task.create(project_id=project_id, org_id=org_id, title="Refund FAQ")
    uow.tasks.tasks[task.id] = task
    return dict(service=service, uow=uow, task=task, org=org_id, owner=owner, mate=mate, viewer=viewer,
                outsider=outsider, recorder=recorder)


@pytest.mark.asyncio
async def test_members_add_and_read_comments_in_order(world) -> None:
    s, t, org = world["service"], world["task"], world["org"]
    await s.add_comment(task_id=t.id, org_id=org, author_user_id=world["owner"], body="  First  ")
    await s.add_comment(task_id=t.id, org_id=org, author_user_id=world["viewer"], body="Second")

    comments = await s.list_comments(task_id=t.id, org_id=org, user_id=world["mate"])
    assert [c.body for c in comments] == ["First", "Second"]  # trimmed, in order
    assert any(r.action == "task_comment_added" for r in world["uow"].audit_logs.records)


@pytest.mark.asyncio
async def test_non_members_and_other_organizations_cannot_read_or_comment(world) -> None:
    s, t = world["service"], world["task"]
    with pytest.raises(InsufficientTaskPermissionError):
        await s.list_comments(task_id=t.id, org_id=world["org"], user_id=world["outsider"])
    with pytest.raises(InsufficientTaskPermissionError):
        await s.add_comment(task_id=t.id, org_id=world["org"], author_user_id=world["outsider"], body="hi")
    with pytest.raises(TaskNotFoundError):  # another organization: not found, not forbidden
        await s.list_comments(task_id=t.id, org_id=OrgId(new_uuid7()), user_id=world["owner"])


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["", "   ", "x" * 5001])
async def test_empty_or_too_long_comments_are_refused(world, body) -> None:
    with pytest.raises(InvalidTaskCommentError):
        await world["service"].add_comment(
            task_id=world["task"].id, org_id=world["org"], author_user_id=world["owner"], body=body
        )


@pytest.mark.asyncio
async def test_only_the_author_edits(world) -> None:
    s, t, org = world["service"], world["task"], world["org"]
    c = await s.add_comment(task_id=t.id, org_id=org, author_user_id=world["mate"], body="Draft")
    with pytest.raises(TaskCommentNotEditableError):
        await s.edit_comment(comment_id=c.id, org_id=org, actor_user_id=world["owner"], body="Hijack")
    edited = await s.edit_comment(comment_id=c.id, org_id=org, actor_user_id=world["mate"], body="Final")
    assert edited.body == "Final" and edited.edited_at is not None


@pytest.mark.asyncio
async def test_author_or_manager_deletes_and_the_text_is_cleared(world) -> None:
    s, t, org = world["service"], world["task"], world["org"]
    c = await s.add_comment(task_id=t.id, org_id=org, author_user_id=world["mate"], body="Oops")
    with pytest.raises(TaskCommentNotEditableError):  # a viewer is neither author nor manager
        await s.delete_comment(comment_id=c.id, org_id=org, actor_user_id=world["viewer"])
    await s.delete_comment(comment_id=c.id, org_id=org, actor_user_id=world["owner"])  # manager
    [deleted] = await s.list_comments(task_id=t.id, org_id=org, user_id=world["owner"])
    assert deleted.is_deleted and deleted.body == ""
    with pytest.raises(TaskCommentNotEditableError):
        await s.edit_comment(comment_id=c.id, org_id=org, actor_user_id=world["mate"], body="back")


@pytest.mark.asyncio
async def test_comment_of_another_organization_is_not_found(world) -> None:
    s, t, org = world["service"], world["task"], world["org"]
    c = await s.add_comment(task_id=t.id, org_id=org, author_user_id=world["owner"], body="Mine")
    with pytest.raises(TaskCommentNotFoundError):
        await s.delete_comment(comment_id=c.id, org_id=OrgId(new_uuid7()), actor_user_id=world["owner"])


@pytest.mark.asyncio
async def test_mentions_must_be_active_project_members(world) -> None:
    with pytest.raises(InvalidTaskCommentError):
        await world["service"].add_comment(
            task_id=world["task"].id, org_id=world["org"], author_user_id=world["owner"], body="@x",
            mentioned_user_ids=[world["outsider"]],
        )
    assert issubclass(InvalidTaskCommentError, BusinessRuleViolationError)


@pytest.mark.asyncio
async def test_mentioned_people_and_assignees_are_notified_but_not_the_author(world) -> None:
    s, t, org, uow = world["service"], world["task"], world["org"], world["uow"]
    await uow.task_assignments.add(TaskAssignment.create(task_id=t.id, user_id=world["mate"], assigned_by=world["owner"]))
    await uow.task_assignments.add(TaskAssignment.create(task_id=t.id, user_id=world["owner"], assigned_by=world["owner"]))

    await s.add_comment(
        task_id=t.id, org_id=org, author_user_id=world["owner"], body="Please check the wording",
        mentioned_user_ids=[world["viewer"]],
    )

    sent = {r.recipient_user_id: r for r in world["recorder"].requests}
    assert set(sent) == {world["viewer"], world["mate"]}
    assert sent[world["viewer"]].subject == "Owner mentioned you on 'Refund FAQ'"
    assert sent[world["mate"]].subject == "Owner commented on 'Refund FAQ'"
    assert all(r.channel == "in_app" and r.in_app_body == "Please check the wording" for r in sent.values())
