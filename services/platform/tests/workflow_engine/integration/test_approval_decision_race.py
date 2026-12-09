# ruff: noqa: E501  -- fixture wiring and SQL read better on one line
"""C10: concurrent approval decisions against real PostgreSQL.

The real WorkflowExecutionService runs on real, independent database transactions; only
the cross-context ports (project membership, task lookup, org permissions) are the unit
tests' fakes. A gate pauses the first decision after it has written but before it
commits; the second, conflicting decision then runs concurrently.
"""

from __future__ import annotations

import asyncio
import os

import pytest
import pytest_asyncio
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.workflow_engine.application import execution_service as execution_module
from app.workflow_engine.application.action_execution import ActionExecutor
from app.workflow_engine.application.execution_service import WorkflowExecutionService
from app.workflow_engine.application.ports import ProjectMemberSummary, ProjectSummary, TaskSummary
from app.workflow_engine.application.rule_evaluation import RuleEvaluator
from app.workflow_engine.application.state_management import WorkflowStateService
from app.workflow_engine.application.transition_management import WorkflowTransitionService
from app.workflow_engine.application.workflow_management import WorkflowService
from app.workflow_engine.domain.exceptions import ApprovalAlreadyDecidedError
from app.workflow_engine.infrastructure.unit_of_work import WorkflowEngineUnitOfWork
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.workflow_engine.unit.fakes import (
    DenyAllPermissionChecker,
    FakeApproverDirectory,
    FakeBoardsContext,
    FakeProjectContext,
    FakeTasksContext,
    FakeUserDirectory,
    FakeWebhookExecutor,
)

pytestmark = pytest.mark.asyncio

DATABASE_URL = os.environ.get(
    "GUILDDESK_TEST_DATABASE_URL", "postgresql+asyncpg://guilddesk:guilddesk@localhost:5432/guilddesk_test"
)
GATE_TIMEOUT = 10


@pytest_asyncio.fixture
async def env():
    engine = create_async_engine(DATABASE_URL)
    try:
        async with engine.connect():
            pass
    except Exception:
        await engine.dispose()
        pytest.skip("No reachable test database")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id, project_id, task_id = OrgId(new_uuid7()), EntityId(new_uuid7()), EntityId(new_uuid7())
    requester, approver, rejecter = UserId(new_uuid7()), UserId(new_uuid7()), UserId(new_uuid7())
    project = FakeProjectContext(
        project=ProjectSummary(id=project_id, org_id=org_id, workspace_id=new_uuid7(), status="active"),
        members=[
            ProjectMemberSummary(user_id=requester, role="owner", status="active"),
            ProjectMemberSummary(user_id=approver, role="owner", status="active"),
            ProjectMemberSummary(user_id=rejecter, role="owner", status="active"),
        ],
    )
    tasks = FakeTasksContext(
        tasks=[
            TaskSummary(
                id=task_id, project_id=project_id, org_id=org_id, title="t", status="todo",
                priority="high", assignee_ids=(), label_ids=(),
            )
        ]
    )
    deps = {
        "uow_factory": lambda: WorkflowEngineUnitOfWork(factory),
        "dispatcher": EventDispatcher(),
        "permission_checker": DenyAllPermissionChecker(),
        "project_context": project,
    }
    execution = WorkflowExecutionService(
        **deps,
        tasks_context=tasks,
        boards_context=FakeBoardsContext(),
        rule_evaluator=RuleEvaluator(permission_checker=deps["permission_checker"], project_context=project),
        action_executor=ActionExecutor(
            tasks_context=tasks, notification_dispatcher=None, user_directory=FakeUserDirectory(),
            webhook_executor=FakeWebhookExecutor(),
        ),
        approver_directory=FakeApproverDirectory([requester, approver, rejecter]),
    )
    workflow = await WorkflowService(**deps).create_workflow(
        project_id=project_id, org_id=org_id, actor_user_id=approver, name="Approvals"
    )
    states = WorkflowStateService(**deps)
    todo = await states.create_state(workflow_id=workflow.id, actor_user_id=approver, name="Todo", is_initial=True)
    done = await states.create_state(workflow_id=workflow.id, actor_user_id=approver, name="Done", is_final=True)
    transition = await WorkflowTransitionService(**deps).create_transition(
        workflow_id=workflow.id, actor_user_id=approver, name="Ship", from_state_id=todo.id, to_state_id=done.id
    )
    approval = await execution.request_approval(
        transition_id=transition.id, task_id=task_id, actor_user_id=requester
    )
    yield {
        "engine": engine, "execution": execution, "approval_id": approval.id,
        "requester": requester, "approver": approver, "rejecter": rejecter, "workflow_id": workflow.id,
    }
    async with engine.begin() as conn:
        for statement in (
            "DELETE FROM workflow_engine.workflow_approval_requests WHERE transition_id = :t",
            "DELETE FROM workflow_engine.workflow_transitions WHERE id = :t",
            "DELETE FROM workflow_engine.workflow_states WHERE workflow_id = :w",
            "DELETE FROM workflow_engine.workflows WHERE id = :w",
        ):
            await conn.execute(text(statement), {"t": transition.id, "w": workflow.id})
    await engine.dispose()


async def _stored(env) -> tuple:
    async with env["engine"].connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT status, decided_by FROM workflow_engine.workflow_approval_requests "
                    "WHERE id = :id"
                ),
                {"id": env["approval_id"]},
            )
        ).one()


@pytest.mark.parametrize("first_approves", [True, False])
async def test_concurrent_conflicting_decisions_never_both_succeed(env, monkeypatch, first_approves):
    reached, release = asyncio.Event(), asyncio.Event()
    original = execution_module.append_domain_events_to_outbox

    async def gated(*args, **kwargs):  # runs after the decision was written, before commit
        result = await original(*args, **kwargs)
        if not reached.is_set():
            reached.set()
            await asyncio.wait_for(release.wait(), GATE_TIMEOUT)
        return result

    monkeypatch.setattr(execution_module, "append_domain_events_to_outbox", gated)
    first_actor = env["approver"] if first_approves else env["rejecter"]
    second_actor = env["rejecter"] if first_approves else env["approver"]

    first = asyncio.create_task(
        env["execution"].decide_approval(
            approval_id=env["approval_id"], actor_user_id=first_actor, approved=first_approves
        )
    )
    await asyncio.wait_for(reached.wait(), GATE_TIMEOUT)
    second = asyncio.create_task(
        env["execution"].decide_approval(
            approval_id=env["approval_id"], actor_user_id=second_actor, approved=not first_approves
        )
    )
    await asyncio.sleep(0.5)
    release.set()
    first_result, second_result = await asyncio.wait_for(
        asyncio.gather(first, second, return_exceptions=True), 30
    )

    assert not isinstance(first_result, Exception), first_result
    assert isinstance(second_result, ApprovalAlreadyDecidedError), second_result
    status, decided_by = await _stored(env)
    assert status == ("approved" if first_approves else "rejected")
    assert decided_by == first_actor  # the stored actor is the one whose decision stands


async def test_a_decided_request_cannot_be_decided_again(env) -> None:
    await env["execution"].decide_approval(
        approval_id=env["approval_id"], actor_user_id=env["approver"], approved=True
    )
    with pytest.raises(ApprovalAlreadyDecidedError):
        await env["execution"].decide_approval(
            approval_id=env["approval_id"], actor_user_id=env["rejecter"], approved=False
        )
    assert await _stored(env) == ("approved", env["approver"])


async def test_the_database_refuses_to_change_a_decision(env) -> None:
    """Defence in depth: even a direct UPDATE cannot rewrite a decided request."""
    await env["execution"].decide_approval(
        approval_id=env["approval_id"], actor_user_id=env["approver"], approved=True
    )
    with pytest.raises(DBAPIError, match="final"):
        async with env["engine"].begin() as conn:
            await conn.execute(
                text(
                    "UPDATE workflow_engine.workflow_approval_requests "
                    "SET status = 'rejected', decided_by = :u WHERE id = :id"
                ),
                {"u": env["rejecter"], "id": env["approval_id"]},
            )
    assert await _stored(env) == ("approved", env["approver"])


@pytest.mark.parametrize(
    "assignment",
    [
        "status = 'approved'",  # decided without an actor
        "decided_by = gen_random_uuid(), decided_at = now()",  # an actor on a pending request
        "status = 'maybe'",
    ],
)
async def test_the_database_refuses_inconsistent_decision_rows(env, assignment) -> None:
    with pytest.raises(DBAPIError):
        async with env["engine"].begin() as conn:
            await conn.execute(
                text(f"UPDATE workflow_engine.workflow_approval_requests SET {assignment} WHERE id = :id"),
                {"id": env["approval_id"]},
            )
    assert (await _stored(env))[0] == "pending"


# --- M4: no self-approval --------------------------------------------------------------------


async def test_the_requester_cannot_approve_their_own_request(env) -> None:
    from app.workflow_engine.domain.exceptions import SelfApprovalNotAllowedError

    with pytest.raises(SelfApprovalNotAllowedError):
        await env["execution"].decide_approval(
            approval_id=env["approval_id"], actor_user_id=env["requester"], approved=True
        )
    assert await _stored(env) == ("pending", None)


async def test_the_requester_may_withdraw_by_rejecting(env) -> None:
    await env["execution"].decide_approval(
        approval_id=env["approval_id"], actor_user_id=env["requester"], approved=False
    )
    assert await _stored(env) == ("rejected", env["requester"])


async def test_another_authorized_member_can_approve(env) -> None:
    await env["execution"].decide_approval(
        approval_id=env["approval_id"], actor_user_id=env["approver"], approved=True
    )
    assert await _stored(env) == ("approved", env["approver"])


async def test_an_outsider_cannot_decide(env) -> None:
    from app.workflow_engine.domain.exceptions import InsufficientWorkflowPermissionError

    with pytest.raises(InsufficientWorkflowPermissionError):
        await env["execution"].decide_approval(
            approval_id=env["approval_id"], actor_user_id=UserId(new_uuid7()), approved=True
        )
    assert await _stored(env) == ("pending", None)


async def test_the_database_refuses_a_self_approval_written_directly(env) -> None:
    with pytest.raises(DBAPIError):
        async with env["engine"].begin() as conn:
            await conn.execute(
                text(
                    "UPDATE workflow_engine.workflow_approval_requests "
                    "SET status = 'approved', decided_by = requested_by, decided_at = now() WHERE id = :id"
                ),
                {"id": env["approval_id"]},
            )
    assert await _stored(env) == ("pending", None)
