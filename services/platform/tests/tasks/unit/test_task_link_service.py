"""TaskLinkService: linking tasks to orders and tickets, who may, and what readers see."""

import uuid

import pytest

from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.tasks.application.ports import ProjectMemberSummary, ProjectSummary
from app.tasks.application.task_links import TaskLinkService
from app.tasks.domain.entities import Task
from app.tasks.domain.exceptions import InsufficientTaskPermissionError, TaskNotFoundError
from app.tasks.domain.links import MAX_LINKS_PER_TASK, InvalidTaskLinkError, TaskLinkNotFoundError
from tests.tasks.unit.fakes import DenyAllPermissionChecker, FakeProjectContext, FakeTasksUnitOfWork


class FakeTargets:
    """Knows some orders/tickets per org; `hidden_from` users cannot see them."""

    def __init__(self, org_id) -> None:
        self.org_id = org_id
        self.known = {}
        self.hidden_from = set()

    def add(self, kind, title):
        target = uuid.uuid4()
        self.known[(kind, target)] = title
        return target

    async def describe(self, *, org_id, actor_user_id, kind, target_id):
        if org_id != self.org_id or actor_user_id in self.hidden_from:
            return None
        return self.known.get((kind, target_id))


@pytest.fixture
def world():
    org_id, project_id = OrgId(new_uuid7()), EntityId(new_uuid7())
    owner, viewer, outsider = (UserId(new_uuid7()) for _ in range(3))
    uow = FakeTasksUnitOfWork()
    project_context = FakeProjectContext(
        project=ProjectSummary(id=project_id, org_id=org_id, workspace_id=new_uuid7(), status="active"),
        members=[
            ProjectMemberSummary(user_id=owner, role="owner", status="active"),
            ProjectMemberSummary(user_id=viewer, role="viewer", status="active"),
        ],
    )
    targets = FakeTargets(org_id)
    service = TaskLinkService(uow_factory=lambda: uow, permission_checker=DenyAllPermissionChecker(),
                              project_context=project_context, resolver=targets)
    task = Task.create(project_id=project_id, org_id=org_id, title="Design logo")
    uow.tasks.tasks[task.id] = task
    return dict(service=service, uow=uow, task=task, org=org_id, owner=owner, viewer=viewer, outsider=outsider,
                targets=targets)


@pytest.mark.asyncio
async def test_link_an_order_and_a_ticket_and_find_the_task_from_each(world) -> None:
    s, t, org, owner = world["service"], world["task"], world["org"], world["owner"]
    order = world["targets"].add("order", "#3 Logo")
    ticket = world["targets"].add("ticket", "#7 Need a logo")

    await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="ticket", target_id=ticket)

    links = await s.list_links(task_id=t.id, org_id=org, actor_user_id=world["viewer"])
    assert [(l.kind, l.title) for l in links] == [("order", "#3 Logo"), ("ticket", "#7 Need a logo")]
    for kind, target in (("order", order), ("ticket", ticket)):
        found = await s.tasks_for_target(org_id=org, actor_user_id=owner, kind=kind, target_id=target)
        assert [f.title for f in found] == ["Design logo"]
    assert [r.action for r in world["uow"].audit_logs.records] == ["task_linked", "task_linked"]


@pytest.mark.asyncio
async def test_unknown_foreign_or_invisible_targets_cannot_be_linked(world) -> None:
    s, t, org, owner = world["service"], world["task"], world["org"], world["owner"]
    with pytest.raises(InvalidTaskLinkError):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=uuid.uuid4())
    order = world["targets"].add("order", "#1 X")
    with pytest.raises(InvalidTaskLinkError):  # an order id given as a ticket
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="ticket", target_id=order)
    world["targets"].hidden_from.add(owner)
    with pytest.raises(InvalidTaskLinkError):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    with pytest.raises(InvalidTaskLinkError):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="invoice", target_id=order)
    assert world["uow"].task_links.links == {}


@pytest.mark.asyncio
async def test_duplicates_and_too_many_links_are_refused(world) -> None:
    s, t, org, owner = world["service"], world["task"], world["org"], world["owner"]
    order = world["targets"].add("order", "#1 X")
    await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    with pytest.raises(InvalidTaskLinkError):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    for i in range(MAX_LINKS_PER_TASK - 1):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="ticket",
                         target_id=world["targets"].add("ticket", f"#{i}"))
    with pytest.raises(InvalidTaskLinkError):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="ticket",
                         target_id=world["targets"].add("ticket", "one too many"))


@pytest.mark.asyncio
async def test_viewers_and_outsiders_cannot_change_links(world) -> None:
    s, t, org, owner = world["service"], world["task"], world["org"], world["owner"]
    order = world["targets"].add("order", "#1 X")
    with pytest.raises(InsufficientTaskPermissionError):
        await s.add_link(task_id=t.id, org_id=org, actor_user_id=world["viewer"], kind="order", target_id=order)
    link = await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    with pytest.raises(InsufficientTaskPermissionError):
        await s.remove_link(link_id=link.id, org_id=org, actor_user_id=world["viewer"])
    with pytest.raises(InsufficientTaskPermissionError):
        await s.list_links(task_id=t.id, org_id=org, actor_user_id=world["outsider"])
    # an outsider asking from the target's side sees nothing rather than an error
    assert await s.tasks_for_target(org_id=org, actor_user_id=world["outsider"], kind="order", target_id=order) == []

    await s.remove_link(link_id=link.id, org_id=org, actor_user_id=owner)
    assert await s.tasks_for_target(org_id=org, actor_user_id=owner, kind="order", target_id=order) == []


@pytest.mark.asyncio
async def test_other_organizations_cannot_reach_links_or_tasks(world) -> None:
    s, t, org, owner = world["service"], world["task"], world["org"], world["owner"]
    other_org = OrgId(new_uuid7())
    order = world["targets"].add("order", "#1 X")
    link = await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    with pytest.raises(TaskNotFoundError):
        await s.list_links(task_id=t.id, org_id=other_org, actor_user_id=owner)
    with pytest.raises(TaskLinkNotFoundError):
        await s.remove_link(link_id=link.id, org_id=other_org, actor_user_id=owner)
    assert await s.tasks_for_target(org_id=other_org, actor_user_id=owner, kind="order", target_id=order) == []


@pytest.mark.asyncio
async def test_archived_or_deleted_tasks_drop_out_of_a_targets_list(world) -> None:
    s, t, org, owner = world["service"], world["task"], world["org"], world["owner"]
    order = world["targets"].add("order", "#1 X")
    await s.add_link(task_id=t.id, org_id=org, actor_user_id=owner, kind="order", target_id=order)
    t.is_archived = True
    assert await s.tasks_for_target(org_id=org, actor_user_id=owner, kind="order", target_id=order) == []
