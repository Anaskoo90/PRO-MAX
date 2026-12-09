"""API contract for saving webhook actions (P0-1 save-time check).

Runs the real FastAPI app (routing, authentication, error handlers) without
its lifespan or a database: the transition service is the real
``WorkflowTransitionService`` over the in-memory unit-of-work fakes."""

from __future__ import annotations

import asyncio

import pytest
from app.main import app, identity_module
from app.platform_core.events.dispatcher import EventDispatcher
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.workflow_engine.application.ports import ProjectMemberSummary, ProjectSummary
from app.workflow_engine.application.state_management import WorkflowStateService
from app.workflow_engine.application.transition_management import WorkflowTransitionService
from app.workflow_engine.application.workflow_management import WorkflowService
from app.workflow_engine.presentation import deps as workflow_deps
from fastapi.testclient import TestClient

from tests.api_session_stub import allow_active_test_sessions, issue_session_bound_test_token
from tests.workflow_engine.unit.fakes import (
    AllowAllPermissionChecker,
    FakeProjectContext,
    FakeWorkflowEngineUnitOfWork,
)


@pytest.fixture
def api():
    org_id, project_id, actor_id = OrgId(new_uuid7()), EntityId(new_uuid7()), UserId(new_uuid7())
    uow = FakeWorkflowEngineUnitOfWork()
    project_context = FakeProjectContext(
        project=ProjectSummary(
            id=project_id, org_id=org_id, workspace_id=new_uuid7(), status="active"
        ),
        members=[ProjectMemberSummary(user_id=actor_id, role="contributor", status="active")],
    )
    kwargs = dict(
        uow_factory=lambda: uow,
        dispatcher=EventDispatcher(),
        permission_checker=AllowAllPermissionChecker(),
        project_context=project_context,
    )
    workflows, states, transitions = (
        WorkflowService(**kwargs),
        WorkflowStateService(**kwargs),
        WorkflowTransitionService(**kwargs),
    )

    async def make_transition():
        workflow = await workflows.create_workflow(
            project_id=project_id, org_id=org_id, actor_user_id=actor_id, name="Demo"
        )
        todo = await states.create_state(
            workflow_id=workflow.id, actor_user_id=actor_id, name="Todo", is_initial=True
        )
        done = await states.create_state(
            workflow_id=workflow.id, actor_user_id=actor_id, name="Done"
        )
        return await transitions.create_transition(
            workflow_id=workflow.id,
            actor_user_id=actor_id,
            name="Go",
            from_state_id=todo.id,
            to_state_id=done.id,
        )

    transition = asyncio.run(make_transition())
    token = issue_session_bound_test_token(
        identity_module.token_service, user_id=actor_id, org_id=org_id
    )
    previous = app.dependency_overrides.get(workflow_deps.get_workflow_transition_service)
    app.dependency_overrides[workflow_deps.get_workflow_transition_service] = lambda: transitions
    try:
        with allow_active_test_sessions(app):
            yield TestClient(app), transition.id, {"Authorization": f"Bearer {token}"}
    finally:
        if previous is None:
            app.dependency_overrides.pop(workflow_deps.get_workflow_transition_service, None)
        else:
            app.dependency_overrides[workflow_deps.get_workflow_transition_service] = previous


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/events",
        "https://hooks.example.com:8443/events",
        "https://hooks.example.com:6379/events",
        "https://127.0.0.1/events",
        "https://169.254.169.254/latest/meta-data",
        "https://[::ffff:127.0.0.1]/events",
        "https://[64:ff9b::a9fe:a9fe]/events",
        "https://user:pw@hooks.example.com/events",
    ],
)
def test_saving_an_undeliverable_webhook_returns_422_and_stores_nothing(api, url: str) -> None:
    client, transition_id, headers = api
    response = client.post(
        f"/api/v1/transitions/{transition_id}/actions",
        json={"action_type": "execute_webhook", "config": {"url": url}},
        headers=headers,
    )
    assert response.status_code == 422, response.text
    assert "example" not in response.text and "169.254" not in response.text
    listed = client.get(f"/api/v1/transitions/{transition_id}/actions", headers=headers)
    assert listed.status_code == 200 and listed.json()["data"] == []


def test_saving_a_deliverable_webhook_succeeds(api) -> None:
    client, transition_id, headers = api
    response = client.post(
        f"/api/v1/transitions/{transition_id}/actions",
        json={
            "action_type": "execute_webhook",
            "config": {"url": "https://hooks.example.com/events"},
        },
        headers=headers,
    )
    assert response.status_code in (200, 201), response.text
    assert response.json()["data"]["config"] == {"url": "https://hooks.example.com/events"}
