"""F-01 regression: overlapping writers must not silently overwrite each other.

Every aggregate repository's ``update()`` used to validate the version with a
read-then-compare in Python and then write with an UPDATE that carried no
version predicate. Two transactions that overlapped (both compared before
either wrote) therefore both committed and the second silently overwrote the
first (a lost update, with the version bumped only once for two writes).

These tests use two independent, committed database sessions against a real
PostgreSQL, because row locks and conflicting writes only exist between
separate transactions. An asyncio gate makes the interleaving deterministic:
writer A calls ``update()`` and then lingers before committing; writer B,
started while A is still open, calls ``update()`` on the same aggregate.
Correct behaviour: B waits for A's row lock and then fails with
ConcurrencyConflictError; A's write is the one that persists, exactly one
version bump.

All rows the tests create are deleted afterwards.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest
from app.boards.domain.entities import Board, BoardColumn, Sprint, Swimlane
from app.boards.infrastructure.unit_of_work import BoardsUnitOfWork
from app.discord_integration.domain.entities import GuildLink
from app.discord_integration.infrastructure.unit_of_work import DiscordIntegrationUnitOfWork
from app.identity.domain.entities import User
from app.identity.domain.organization import Organization
from app.identity.domain.rbac import Role
from app.identity.domain.team import Team
from app.identity.domain.value_objects import Email
from app.identity.infrastructure.unit_of_work import IdentityUnitOfWork
from app.platform_core.errors.domain_exceptions import ConcurrencyConflictError
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.projects.domain.entities import Project, ProjectTemplate, Workspace
from app.projects.infrastructure.unit_of_work import ProjectsUnitOfWork
from app.tasks.domain.entities import Label, Task
from app.tasks.infrastructure.unit_of_work import TasksUnitOfWork
from app.ticket_system.domain.entities import Ticket, TicketCategory
from app.ticket_system.domain.value_objects import TicketActor
from app.ticket_system.infrastructure.unit_of_work import TicketUnitOfWork
from app.workflow_engine.domain.entities import (
    WorkflowChecklistItem,
    WorkflowDefinition,
    WorkflowState,
    WorkflowTransition,
)
from app.workflow_engine.infrastructure.unit_of_work import WorkflowEngineUnitOfWork
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.identity.integration.conftest import TEST_DATABASE_URL

pytestmark = pytest.mark.asyncio

APP_ROOT = pathlib.Path(__file__).resolve().parents[2] / "app"


@dataclass
class Built:
    repo: str  # attribute name of the repository on the unit of work
    entity: object
    attr: str  # a plain attribute both writers change
    cleanup: list[tuple[str, object]]  # (schema.table, id) deleted in this order afterwards


@dataclass
class Case:
    name: str
    uow_cls: type
    build: Callable[[object], Awaitable[Built]]


def _org() -> OrgId:
    return OrgId(new_uuid7())


def _uniq() -> str:
    return uuid.uuid4().hex[:12]


async def _identity_org(uow) -> Organization:
    org = Organization.create(
        name="Lost Update Org", slug=f"lu-{_uniq()}", owner_user_id=UserId(new_uuid7())
    )
    await uow.organizations.add(org)
    await uow.session.flush()
    return org


async def _user(uow) -> Built:
    org = await _identity_org(uow)
    user = User.register(
        org_id=org.id,
        email=Email(f"lu-{_uniq()}@example.com"),
        password_hash="x",
        display_name="orig",
    )
    await uow.users.add(user)
    await uow.session.flush()
    return Built(
        "users",
        user,
        "display_name",
        [("identity.users", user.id), ("identity.organizations", org.id)],
    )


async def _role(uow) -> Built:
    org = await _identity_org(uow)
    role = Role.create_custom_role(org_id=org.id, name=f"role-{_uniq()}", description="orig")
    await uow.roles.add(role)
    await uow.session.flush()
    return Built(
        "roles",
        role,
        "description",
        [("identity.roles", role.id), ("identity.organizations", org.id)],
    )


async def _team(uow) -> Built:
    org = await _identity_org(uow)
    team = Team.create(org_id=org.id, name=f"team-{_uniq()}")
    await uow.teams.add(team)
    await uow.session.flush()
    return Built(
        "teams", team, "name", [("identity.teams", team.id), ("identity.organizations", org.id)]
    )


async def _workspace(uow) -> Built:
    ws = Workspace.create(org_id=_org(), name="orig", slug=f"ws-{_uniq()}")
    await uow.workspaces.add(ws)
    await uow.session.flush()
    return Built("workspaces", ws, "name", [("projects.workspaces", ws.id)])


async def _project(uow) -> Built:
    org = _org()
    workspace = Workspace.create(org_id=org, name="ws", slug=f"ws-{_uniq()}")
    await uow.workspaces.add(workspace)
    await uow.session.flush()
    project = Project.create(workspace_id=workspace.id, org_id=org, name="orig")
    await uow.projects.add(project)
    await uow.session.flush()
    return Built(
        "projects",
        project,
        "name",
        [("projects.projects_table", project.id), ("projects.workspaces", workspace.id)],
    )


async def _template(uow) -> Built:
    template = ProjectTemplate.create(org_id=_org(), name=f"tpl-{_uniq()}")
    await uow.project_templates.add(template)
    await uow.session.flush()
    return Built(
        "project_templates", template, "name", [("projects.project_templates", template.id)]
    )


async def _task(uow) -> Built:
    task = Task.create(project_id=EntityId(new_uuid7()), org_id=_org(), title="orig")
    await uow.tasks.add(task)
    await uow.session.flush()
    return Built("tasks", task, "title", [("tasks.tasks_table", task.id)])


async def _label(uow) -> Built:
    label = Label.create(project_id=EntityId(new_uuid7()), name=f"lbl-{_uniq()}", color="#112233")
    await uow.labels.add(label)
    await uow.session.flush()
    return Built("labels", label, "name", [("tasks.labels", label.id)])


async def _board(uow) -> Built:
    board = Board.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="orig")
    await uow.boards.add(board)
    await uow.session.flush()
    return Built("boards", board, "name", [("boards.boards_table", board.id)])


async def _column(uow) -> Built:
    board = Board.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="b")
    await uow.boards.add(board)
    await uow.session.flush()
    column = BoardColumn.create(board_id=board.id, name="orig", position=1.0)
    await uow.board_columns.add(column)
    await uow.session.flush()
    return Built(
        "board_columns",
        column,
        "name",
        [("boards.board_columns", column.id), ("boards.boards_table", board.id)],
    )


async def _sprint(uow) -> Built:
    board = Board.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="b")
    await uow.boards.add(board)
    await uow.session.flush()
    sprint = Sprint.create(board_id=board.id, name="orig")
    await uow.sprints.add(sprint)
    await uow.session.flush()
    return Built(
        "sprints",
        sprint,
        "name",
        [("boards.sprints", sprint.id), ("boards.boards_table", board.id)],
    )


async def _swimlane(uow) -> Built:
    board = Board.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="b")
    await uow.boards.add(board)
    await uow.session.flush()
    swimlane = Swimlane.create(board_id=board.id, name="orig", position=1.0)
    await uow.swimlanes.add(swimlane)
    await uow.session.flush()
    return Built(
        "swimlanes",
        swimlane,
        "name",
        [("boards.swimlanes", swimlane.id), ("boards.boards_table", board.id)],
    )


async def _ticket_category(uow) -> Built:
    cat = TicketCategory.create(
        org_id=_org(),
        discord_guild_id=_uniq(),
        name="orig",
        discord_category_channel_id="1",
        staff_discord_role_ids=[],
    )
    await uow.ticket_categories.add(cat)
    await uow.session.flush()
    return Built("ticket_categories", cat, "name", [("ticket_system.ticket_categories", cat.id)])


async def _ticket(uow) -> Built:
    org, guild = _org(), _uniq()
    cat = TicketCategory.create(
        org_id=org,
        discord_guild_id=guild,
        name="c",
        discord_category_channel_id="1",
        staff_discord_role_ids=[],
    )
    await uow.ticket_categories.add(cat)
    await uow.session.flush()
    ticket = Ticket.create(
        org_id=org,
        discord_guild_id=guild,
        ticket_number=1,
        discord_channel_id=_uniq(),
        title="orig",
        opener=TicketActor(discord_user_id="1"),
        category_id=cat.id,
    )
    await uow.tickets.add(ticket)
    await uow.session.flush()
    return Built(
        "tickets",
        ticket,
        "title",
        [("ticket_system.tickets", ticket.id), ("ticket_system.ticket_categories", cat.id)],
    )


async def _guild_link(uow) -> Built:
    link = GuildLink.create(
        org_id=_org(),
        discord_guild_id=_uniq(),
        discord_guild_name="orig",
        linked_by_user_id=UserId(new_uuid7()),
    )
    await uow.guild_links.add(link)
    await uow.session.flush()
    return Built(
        "guild_links", link, "discord_guild_name", [("discord_integration.guild_links", link.id)]
    )


async def _workflow(uow) -> Built:
    wf = WorkflowDefinition.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="orig")
    await uow.workflows.add(wf)
    await uow.session.flush()
    return Built("workflows", wf, "name", [("workflow_engine.workflows", wf.id)])


async def _workflow_state(uow) -> Built:
    wf = WorkflowDefinition.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="wf")
    await uow.workflows.add(wf)
    await uow.session.flush()
    state = WorkflowState.create(workflow_id=wf.id, name="orig", position=1.0)
    await uow.states.add(state)
    await uow.session.flush()
    return Built(
        "states",
        state,
        "name",
        [("workflow_engine.workflow_states", state.id), ("workflow_engine.workflows", wf.id)],
    )


async def _checklist_item(uow) -> Built:
    wf = WorkflowDefinition.create(project_id=EntityId(new_uuid7()), org_id=_org(), name="wf")
    await uow.workflows.add(wf)
    await uow.session.flush()
    a = WorkflowState.create(workflow_id=wf.id, name="a", position=1.0)
    b = WorkflowState.create(workflow_id=wf.id, name="b", position=2.0)
    await uow.states.add(a)
    await uow.states.add(b)
    await uow.session.flush()
    transition = WorkflowTransition.create(
        workflow_id=wf.id, name="t", from_state_id=a.id, to_state_id=b.id, position=1.0
    )
    await uow.transitions.add(transition)
    await uow.session.flush()
    item = WorkflowChecklistItem.create(transition_id=transition.id, label="orig", position=1.0)
    await uow.checklist_items.add(item)
    await uow.session.flush()
    return Built(
        "checklist_items",
        item,
        "label",
        [
            ("workflow_engine.workflow_checklist_items", item.id),
            ("workflow_engine.workflow_transitions", transition.id),
            ("workflow_engine.workflow_states", a.id),
            ("workflow_engine.workflow_states", b.id),
            ("workflow_engine.workflows", wf.id),
        ],
    )


CASES = [
    Case("identity.User", IdentityUnitOfWork, _user),
    Case("identity.Role", IdentityUnitOfWork, _role),
    Case("identity.Team", IdentityUnitOfWork, _team),
    Case("projects.Workspace", ProjectsUnitOfWork, _workspace),
    Case("projects.Project", ProjectsUnitOfWork, _project),
    Case("projects.ProjectTemplate", ProjectsUnitOfWork, _template),
    Case("tasks.Task", TasksUnitOfWork, _task),
    Case("tasks.Label", TasksUnitOfWork, _label),
    Case("boards.Board", BoardsUnitOfWork, _board),
    Case("boards.BoardColumn", BoardsUnitOfWork, _column),
    Case("boards.Sprint", BoardsUnitOfWork, _sprint),
    Case("boards.Swimlane", BoardsUnitOfWork, _swimlane),
    Case("ticket_system.TicketCategory", TicketUnitOfWork, _ticket_category),
    Case("ticket_system.Ticket", TicketUnitOfWork, _ticket),
    Case("discord_integration.GuildLink", DiscordIntegrationUnitOfWork, _guild_link),
    Case("workflow_engine.WorkflowDefinition", WorkflowEngineUnitOfWork, _workflow),
    Case("workflow_engine.WorkflowState", WorkflowEngineUnitOfWork, _workflow_state),
    Case("workflow_engine.WorkflowChecklistItem", WorkflowEngineUnitOfWork, _checklist_item),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
async def test_overlapping_writers_cannot_both_commit(case: Case) -> None:
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        try:
            async with engine.connect():
                pass
        except Exception:
            pytest.skip(f"No reachable test database at {TEST_DATABASE_URL}")
        factory = async_sessionmaker(engine, expire_on_commit=False)

        async with case.uow_cls(factory) as setup:
            built = await case.build(setup)
            await setup.commit()
        try:
            entity_id = built.entity.id  # type: ignore[attr-defined]
            writer_a, writer_b = case.uow_cls(factory), case.uow_cls(factory)
            async with writer_a, writer_b:
                repo_a, repo_b = getattr(writer_a, built.repo), getattr(writer_b, built.repo)
                entity_a = await repo_a.get_by_id(entity_id)
                entity_b = await repo_b.get_by_id(entity_id)
                start_version = entity_a.version
                assert entity_b.version == start_version
                a_has_written = asyncio.Event()

                async def first() -> None:
                    setattr(entity_a, built.attr, "written-by-A")
                    await repo_a.update(entity_a)
                    a_has_written.set()
                    await asyncio.sleep(0.4)  # keep A's transaction open while B races it
                    await writer_a.commit()

                async def second() -> None:
                    await a_has_written.wait()
                    setattr(entity_b, built.attr, "written-by-B")
                    await repo_b.update(entity_b)
                    await writer_b.commit()

                result_a, result_b = await asyncio.wait_for(
                    asyncio.gather(first(), second(), return_exceptions=True), timeout=20
                )

            assert result_a is None, f"first writer must succeed, got {result_a!r}"
            assert isinstance(result_b, ConcurrencyConflictError), (
                f"second (overlapping) writer must get ConcurrencyConflictError, got {result_b!r}"
            )
            async with case.uow_cls(factory) as check:
                final = await getattr(check, built.repo).get_by_id(entity_id)
            assert getattr(final, built.attr) == "written-by-A"
            assert final.version == start_version + 1, "two writers must not both bump the version"
        finally:
            async with engine.begin() as connection:
                for table, row_id in built.cleanup:
                    await connection.execute(
                        text(f"DELETE FROM {table} WHERE id = :id"), {"id": row_id}
                    )
    finally:
        await engine.dispose()


def _repository_files() -> list[pathlib.Path]:
    return sorted(
        p for p in APP_ROOT.rglob("*.py") if "infrastructure" in p.parts and "repositor" in p.name
    )


def test_no_repository_update_uses_the_read_then_compare_version_check() -> None:
    """Static guard: the broken pattern must not come back in any repository."""
    offenders: list[str] = []
    for path in _repository_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.AsyncFunctionDef) or node.name != "update":
                continue
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Compare)
                    and isinstance(sub.left, ast.Attribute)
                    and sub.left.attr == "version"
                    and any(isinstance(op, ast.NotEq) for op in sub.ops)
                ):
                    offenders.append(f"{path.relative_to(APP_ROOT)}::update line {sub.lineno}")
    assert not offenders, "read-then-compare optimistic lock found: " + "; ".join(offenders)


# Repositories that enforce the version with their own conditional UPDATE (reviewed).
_OWN_VERSION_CLAIM = {"identity/infrastructure/organization_repository.py"}


def test_every_update_of_a_versioned_table_claims_the_version() -> None:
    """Static guard (review finding C9): an update() of an aggregate whose table has a
    `version` column must claim it, not merely skip the check. Swimlane wrote its version
    column but never checked or advanced it, and the guard above could not see that."""
    import importlib

    offenders: list[str] = []
    for path in _repository_files():
        relative = str(path.relative_to(APP_ROOT))
        if relative in _OWN_VERSION_CLAIM:
            continue
        module = importlib.import_module("app." + relative[:-3].replace("/", "."))
        source = path.read_text()
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.AsyncFunctionDef) or node.name != "update":
                continue
            body = ast.get_source_segment(source, node) or ""
            models = {
                name.id
                for name in ast.walk(node)
                if isinstance(name, ast.Name) and name.id.endswith("OrmModel")
            }
            versioned = [
                m for m in models if "version" in getattr(getattr(module, m, None), "__table__").c
            ]
            if versioned and "claim_version(" not in body:
                offenders.append(f"{relative}::update ({', '.join(sorted(versioned))})")
    assert not offenders, "versioned table updated without claim_version: " + "; ".join(
        offenders
    )
