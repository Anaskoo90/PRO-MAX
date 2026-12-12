# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Every API endpoint, over real HTTP, through the whole application.

1. No endpoint outside the public list answers without a sign-in.
2. Another organization can never read or change this organization's things (never 2xx).
3. The endpoints with no other HTTP-level test work end to end with valid input
   (projects, workspaces, tasks, labels, relations, boards, columns, swimlanes, sprints,
   cards, automations, approvals, checklists, roles, teams, orders, comments, settings).

Failures are collected and reported together, so one run shows every broken endpoint.
"""

from __future__ import annotations

import re
import uuid

import pytest

from app.identity.domain.entities import User
from app.identity.domain.rbac import UserRoleAssignment
from app.identity.domain.value_objects import Email
from app.main import app, identity_module
from app.platform_core.security.hashing import PasswordHashingService
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="session")

# Reachable without a user session (public, or authenticated another way: bot secret, OAuth).
_PUBLIC = re.compile(
    r"^/api/v1/("
    r"auth/(login|refresh|logout|mfa/verify|password/forgot|password/reset|email/resend-verification|organizations/find)"
    r"|auth/oauth2?/.*|organizations/register|invitations/accept|users/me/email/verify"
    r"|discord/(setup/complete|interactions|guilds/[^/]+/(status|unlink|ticket-categories.*)|tickets.*)"
    r")$"
)


async def _seed_and_owner(http_env, tenant) -> None:
    """Seed the permission catalog (the app does it at startup) and make the user org_owner."""
    from app.main import (
        AI_PERMISSION_CATALOG, BOARDS_PERMISSION_CATALOG, DISCORD_PERMISSION_CATALOG, PROJECTS_PERMISSION_CATALOG,
        TASKS_PERMISSION_CATALOG, TICKET_PERMISSION_CATALOG, WORKFLOW_PERMISSION_CATALOG,
    )

    await identity_module.seed(
        extra_permissions=(
            *PROJECTS_PERMISSION_CATALOG, *TASKS_PERMISSION_CATALOG, *BOARDS_PERMISSION_CATALOG,
            *WORKFLOW_PERMISSION_CATALOG, *DISCORD_PERMISSION_CATALOG, *TICKET_PERMISSION_CATALOG,
            *AI_PERMISSION_CATALOG,
        )
    )
    async with http_env.make_uow() as uow:
        role = await uow.roles.get_by_name(None, "org_owner")
        await uow.user_role_assignments.add(
            UserRoleAssignment.create(user_id=tenant.user.id, role_id=role.id, org_id=tenant.org_id)
        )
        await uow.commit()


async def _add_member(http_env, tenant, tag: str) -> User:
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = User.register(
        org_id=tenant.org_id, email=Email(email), password_hash=PasswordHashingService().hash(PASSWORD),
        display_name=tag,
    )
    user.verify_email()
    async with http_env.make_uow() as uow:
        await uow.users.add(user)
        role = await uow.roles.get_by_name(None, "member")
        await uow.user_role_assignments.add(
            UserRoleAssignment.create(user_id=user.id, role_id=role.id, org_id=tenant.org_id)
        )
        await uow.commit()
    return user


class Caller:
    def __init__(self, client, headers):
        self.client, self.headers, self.failures = client, headers, []

    async def __call__(self, method: str, path: str, expect=(200, 201, 204), json=None, label: str = ""):
        response = await self.client.request(method, API + path, json=json, headers=self.headers)
        if response.status_code not in (expect if isinstance(expect, tuple) else (expect,)):
            self.failures.append(f"{method} {path} {label}-> {response.status_code}: {response.text[:200]}")
            return None
        if response.status_code == 204 or not response.content:
            return {}
        body = response.json()
        return body.get("data", body) if isinstance(body, dict) else body


def _api_routes():
    spec = app.openapi()
    for path, ops in spec["paths"].items():
        for method in ops:
            if method in ("get", "post", "put", "patch", "delete") and path.startswith("/api/v1/"):
                yield method.upper(), path


async def test_no_private_endpoint_answers_without_a_session(http_env) -> None:
    failures = []
    for method, path in _api_routes():
        if _PUBLIC.match(path):
            continue
        concrete = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        response = await http_env.client.request(method, concrete, json={})
        if response.status_code not in (401, 403):
            failures.append(f"{method} {path} -> {response.status_code}")
    assert not failures, "Answered without a session:\n" + "\n".join(failures)


async def _build_world(call: Caller, org_id, owner_id, mate_id) -> dict:
    w: dict = {}
    run = uuid.uuid4().hex[:6]
    w["ws"] = (await call("POST", "/workspaces", json={"name": "Ops", "slug": f"ops-{run}"}))["id"]
    await call("POST", f"/workspaces/{w['ws']}/members", json={"user_id": str(mate_id), "role": "member"})
    w["project"] = (await call("POST", f"/workspaces/{w['ws']}/projects", json={"name": "Launch"}))["id"]
    statuses = ["todo", "in_progress", "review", "done"]
    await call("PUT", f"/projects/{w['project']}/workflow", json={
        "name": "Simple", "statuses": statuses, "transitions": {s: [x for x in statuses if x != s] for s in statuses}})
    for title in ("t1", "t2", "t3"):
        w[title] = (await call("POST", f"/projects/{w['project']}/tasks", json={"title": title}))["id"]
    w["board"] = (await call("POST", f"/projects/{w['project']}/boards", json={"name": "Main"}))["id"]
    w["col1"] = (await call("POST", f"/boards/{w['board']}/columns", json={"name": "To do", "mapped_task_status": "todo"}))["id"]
    w["col2"] = (await call("POST", f"/boards/{w['board']}/columns", json={"name": "Doing", "mapped_task_status": "in_progress"}))["id"]
    w["card1"] = (await call("POST", f"/boards/{w['board']}/cards", json={"task_id": w["t1"], "column_id": w["col1"]}))["id"]
    w["card2"] = (await call("POST", f"/boards/{w['board']}/cards", json={"task_id": w["t2"], "column_id": w["col1"]}))["id"]
    w["label"] = (await call("POST", f"/projects/{w['project']}/labels", json={"name": "Bug", "color": "#FF0000"}))["id"]
    w["wf"] = (await call("POST", f"/projects/{w['project']}/workflows", json={"name": "Approval"}))["id"]
    w["s1"] = (await call("POST", f"/workflows/{w['wf']}/states", json={"name": "Open", "is_initial": True}))["id"]
    w["s2"] = (await call("POST", f"/workflows/{w['wf']}/states", json={"name": "Approved", "is_final": True}))["id"]
    w["tr"] = (await call("POST", f"/workflows/{w['wf']}/transitions", json={
        "name": "Approve", "from_state_id": w["s1"], "to_state_id": w["s2"]}))["id"]
    w["order"] = (await call("POST", f"/organizations/{org_id}/orders", json={
        "title": "Boost", "amount": "10", "currency": "USD"}))["id"]
    return w


async def test_endpoints_without_other_http_tests_work_end_to_end(http_env) -> None:
    a = await http_env.create_tenant("sweep")
    await _seed_and_owner(http_env, a)
    mate = await _add_member(http_env, a, "mate")
    owner_h = http_env.bearer(await http_env.login_ok(a))
    call = Caller(http_env.client, owner_h)
    org, owner_id, mate_id = a.org_id, a.user.id, mate.id
    w = await _build_world(call, org, owner_id, mate_id)
    assert not call.failures, "World setup failed:\n" + "\n".join(call.failures)
    P, T1, T2, T3, B = w["project"], w["t1"], w["t2"], w["t3"], w["board"]

    # Projects and workspaces
    await call("PUT", f"/workspaces/{w['ws']}/settings", json={"settings": {"theme": "dark"}})
    await call("PUT", f"/projects/{P}/metadata", json={"metadata": {"client": "ACME"}})
    await call("PUT", f"/projects/{P}/settings", json={"settings": {"wip": True}})
    await call("POST", f"/projects/{P}/status", json={"status": "on_hold"})
    await call("POST", f"/projects/{P}/status", json={"status": "active"})
    await call("POST", f"/projects/{P}/visibility", json={"visibility": "workspace"})
    await call("POST", f"/projects/{P}/members/invite", json={"email": mate.email.value, "role": "contributor"})
    mate_h = http_env.bearer(await http_env.login_ok(type(a)(org_id=org, slug=a.slug, user=mate, email=mate.email.value)))
    mate_call = Caller(http_env.client, mate_h)
    await mate_call("POST", f"/projects/{P}/members/accept")
    spare = (await call("POST", f"/workspaces/{w['ws']}/projects", json={"name": "Spare"}))["id"]
    await call("POST", f"/projects/{spare}/archive")
    await call("POST", f"/projects/{spare}/unarchive")
    tpl = await call("GET", f"/organizations/{org}/project-templates")
    imported = await call("POST", "/project-templates/import", json={"data": {"name": "Imported", "description": "", "default_settings": {}, "default_metadata": {}, "default_visibility": "workspace"}}, label="(import)")
    if imported:
        await call("POST", f"/project-templates/{imported['id']}/set-default")
    ws2 = (await call("POST", "/workspaces", json={"name": "Old", "slug": f"old-{uuid.uuid4().hex[:6]}"}))["id"]
    await call("POST", f"/workspaces/{ws2}/archive")
    await call("POST", f"/workspaces/{ws2}/reactivate")
    await call("DELETE", f"/workspaces/{w['ws']}/members/{mate_id}")
    await call("POST", f"/workspaces/{w['ws']}/members", json={"user_id": str(mate_id), "role": "member"})

    # Tasks: status, priority, dates, duplicate, archive/restore, assignment, hierarchy, relations
    await call("POST", f"/tasks/{T3}/status", json={"status": "in_progress"})
    await call("POST", f"/tasks/{T3}/priority", json={"priority": "high"})
    await call("PUT", f"/tasks/{T3}/dates", json={"due_date": "2000-01-01T00:00:00Z"})
    overdue = await call("GET", f"/projects/{P}/tasks/overdue")
    if overdue is not None and not any(t["id"] == T3 for t in overdue):
        call.failures.append("GET overdue: task with a past due date is not listed")
    dup = await call("POST", f"/tasks/{T3}/duplicate", json={"title": "t3 copy"})
    if dup:
        await call("POST", f"/tasks/{dup['id']}/archive")
        await call("POST", f"/tasks/{dup['id']}/restore")
    await call("POST", f"/tasks/{T3}/assignments", json={"assignee_user_id": str(owner_id)})
    await call("POST", f"/tasks/{T3}/assignments/reassign", json={"from_user_id": str(owner_id), "to_user_id": str(mate_id)})
    history = await call("GET", f"/tasks/{T3}/assignments/history")
    if history is not None and len(history) < 2:
        call.failures.append(f"GET assignments/history: expected 2+ entries, got {len(history)}")
    await call("DELETE", f"/tasks/{T3}/assignments/{mate_id}")
    await call("POST", f"/tasks/{T1}/labels/{w['label']}")
    labels = await call("GET", f"/tasks/{T1}/labels")
    if labels is not None and [l["id"] for l in labels] != [w["label"]]:
        call.failures.append("GET task labels: label not attached")
    await call("PATCH", f"/labels/{w['label']}", json={"name": "Defect", "color": "#00FF00"})
    await call("DELETE", f"/tasks/{T1}/labels/{w['label']}")
    temp_label = (await call("POST", f"/projects/{P}/labels", json={"name": "Temp", "color": "#123456"}))
    if temp_label:
        await call("DELETE", f"/labels/{temp_label['id']}")
    await call("PUT", f"/tasks/{T2}/parent", json={"parent_task_id": T1})
    subtasks = await call("GET", f"/tasks/{T1}/subtasks")
    if subtasks is not None and [t["id"] for t in subtasks] != [T2]:
        call.failures.append("GET subtasks: child not listed")
    await call("PUT", f"/tasks/{T2}/parent", json={"parent_task_id": None})
    await call("POST", f"/tasks/{T2}/dependencies", json={"depends_on_task_id": T1})
    blocked = await call("GET", f"/tasks/{T2}/is-blocked")
    await call("GET", f"/tasks/{T2}/blocked-by")
    if blocked is not None and not (blocked.get("is_blocked") if isinstance(blocked, dict) else blocked):
        call.failures.append(f"GET is-blocked: expected blocked, got {blocked}")
    await call("DELETE", f"/tasks/{T2}/dependencies/{T1}")
    await call("POST", f"/tasks/{T1}/related", json={"related_task_id": T3})
    await call("GET", f"/tasks/{T1}/related")
    await call("DELETE", f"/tasks/{T1}/related/{T3}")
    await call("PUT", f"/tasks/{T3}/move", json={"previous_task_id": None, "next_task_id": T1})
    await call("GET", f"/projects/{P}/tasks/auto-order")

    # Comments and orders
    comment = await call("POST", f"/tasks/{T1}/comments", json={"body": "Hi", "mentioned_user_ids": [str(mate_id)]})
    await call("GET", f"/tasks/{T1}/comments")
    if comment:
        await call("PATCH", f"/task-comments/{comment['id']}", json={"body": "Hello"})
        await call("DELETE", f"/task-comments/{comment['id']}")
    await call("GET", f"/organizations/{org}/orders")
    await call("GET", f"/organizations/{org}/orders/{w['order']}")
    await call("PATCH", f"/organizations/{org}/orders/{w['order']}", json={"payment_status": "received"})

    # Boards: settings, swimlanes, columns, cards, sprints
    await call("PUT", f"/boards/{B}/settings", json={"patch": {"show_estimates": True}})
    await call("POST", f"/boards/{B}/swimlane-strategy", json={"strategy": "priority"})
    await call("GET", f"/boards/{B}/swimlanes/dynamic-groups")
    await call("POST", f"/boards/{B}/swimlane-strategy", json={"strategy": "custom"}, label="(custom)")
    lane1 = await call("POST", f"/boards/{B}/swimlanes", json={"name": "Urgent"})
    lane2 = await call("POST", f"/boards/{B}/swimlanes", json={"name": "Later"})
    await call("GET", f"/boards/{B}/swimlanes")
    if lane1 and lane2:
        await call("PATCH", f"/swimlanes/{lane1['id']}", json={"name": "Now"})
        await call("POST", f"/swimlanes/{lane2['id']}/reorder", json={"previous_swimlane_id": None, "next_swimlane_id": lane1["id"]})
        await call("DELETE", f"/swimlanes/{lane2['id']}")
    await call("PATCH", f"/columns/{w['col2']}", json={"name": "In progress"})
    await call("PUT", f"/columns/{w['col2']}/wip-limit", json={"wip_limit": 3})
    await call("PUT", f"/columns/{w['col2']}/color", json={"color": "#3366FF"})
    await call("PUT", f"/columns/{w['col2']}/policies", json={"policies": {"definition_of_done": "reviewed"}})
    await call("PUT", f"/columns/{w['col2']}/mapped-status", json={"status": "in_progress"})
    await call("POST", f"/columns/{w['col2']}/reorder", json={"previous_column_id": None, "next_column_id": w["col1"]})
    spare_col = await call("POST", f"/boards/{B}/columns", json={"name": "Spare"})
    if spare_col:
        await call("DELETE", f"/columns/{spare_col['id']}")
    await call("POST", "/cards/batch-move", json={"moves": [{"card_id": w["card1"], "column_id": w["col2"]}]})
    await call("POST", f"/cards/{w['card2']}/reorder", json={"previous_card_id": None, "next_card_id": None})
    await call("PUT", f"/cards/{w['card2']}/estimate", json={"estimate_type": "story_points", "value": 3})
    sprint = await call("POST", f"/boards/{B}/sprints", json={"name": "Sprint 1", "goal": "Ship"})
    await call("GET", f"/boards/{B}/sprints")
    if sprint:
        S = sprint["id"]
        await call("POST", f"/cards/{w['card2']}/assign-to-sprint", json={"sprint_id": S})
        await call("GET", f"/sprints/{S}/backlog")
        await call("POST", f"/sprints/{S}/start")
        await call("GET", f"/sprints/{S}/burndown")
        await call("POST", f"/cards/{w['card2']}/remove-from-sprint")
        await call("POST", f"/sprints/{S}/complete")
        await call("GET", f"/sprints/{S}/velocity")
        sprint2 = await call("POST", f"/boards/{B}/sprints", json={"name": "Sprint 2"})
        if sprint2:
            await call("POST", f"/sprints/{sprint2['id']}/cancel")
    await call("POST", f"/cards/{w['card2']}/move-to-backlog")
    spare_board = await call("POST", f"/projects/{P}/boards", json={"name": "Spare"})
    if spare_board:
        await call("POST", f"/boards/{spare_board['id']}/archive")
        await call("POST", f"/boards/{spare_board['id']}/restore")

    # Automations: states, transitions, rules, conditions, checklist, approvals
    WF, S1, S2, TR = w["wf"], w["s1"], w["s2"], w["tr"]
    s3 = await call("POST", f"/workflows/{WF}/states", json={"name": "Extra"})
    if s3:
        await call("PATCH", f"/states/{s3['id']}", json={"name": "Extra step"})
        await call("PUT", f"/states/{s3['id']}/hidden", json={"value": True})
        await call("PUT", f"/states/{s3['id']}/mapped-status", json={"status": "review"})
        await call("POST", f"/states/{s3['id']}/reorder", json={"previous_state_id": S1, "next_state_id": S2})
        await call("PUT", f"/states/{s3['id']}/archived", json={"value": True})
        await call("DELETE", f"/states/{s3['id']}")
    await call("PUT", f"/states/{S2}/final", json={"value": True})
    await call("POST", f"/states/{S1}/set-initial")
    await call("PUT", f"/transitions/{TR}/automatic", json={"is_automatic": False})
    await call("POST", f"/transitions/{TR}/disable")
    await call("POST", f"/transitions/{TR}/enable")
    condition = await call("POST", f"/transitions/{TR}/conditions", json={"condition_type": "priority", "operator": "equals", "value": "high"})
    await call("GET", f"/transitions/{TR}/conditions")
    if condition:
        await call("DELETE", f"/conditions/{condition['id']}")
    action = await call("POST", f"/transitions/{TR}/actions", json={"action_type": "create_activity_log", "config": {"message": "approved"}})
    if action:
        await call("DELETE", f"/actions/{action['id']}")
    item = await call("POST", f"/transitions/{TR}/checklist-items", json={"label": "Checked the refund"})
    await call("GET", f"/transitions/{TR}/checklist-items")
    rule = await call("POST", f"/transitions/{TR}/rules", json={"rule_type": "required_approval", "config": {}})
    await call("GET", f"/transitions/{TR}/rules")
    await call("POST", f"/workflows/{WF}/enroll", json={"task_id": T1})
    if item:
        await call("POST", f"/checklist-items/{item['id']}/complete", json={"task_id": T1}, label="(task)")
    approval = await call("POST", f"/transitions/{TR}/approvals", json={"task_id": T1})
    if approval:
        # The requester cannot approve their own request; a teammate can.
        await call("POST", f"/approvals/{approval['id']}/decide", json={"approved": True, "reason": "self"}, expect=(403, 409, 422), label="(self-approval refused)")
        await mate_call("POST", f"/approvals/{approval['id']}/decide", json={"approved": True, "reason": "ok"})
    await call("POST", f"/workflows/{WF}/tasks/{T1}/transition", json={"transition_id": TR, "reason": "done"})
    if rule:
        await call("DELETE", f"/rules/{rule['id']}")
    if item:
        await call("DELETE", f"/checklist-items/{item['id']}")
    spare_wf = await call("POST", f"/projects/{P}/workflows", json={"name": "Spare"})
    if spare_wf:
        await call("POST", f"/workflows/{spare_wf['id']}/archive")
        await call("POST", f"/workflows/{spare_wf['id']}/restore")

    # Identity: roles, teams, settings, preferences, recovery codes
    perms = await call("GET", "/permissions") or []
    role = await call("POST", "/roles", json={"name": f"support-{uuid.uuid4().hex[:4]}", "description": ""})
    if role:
        R = role["id"]
        await call("PATCH", f"/roles/{R}", json={"name": f"agents-{uuid.uuid4().hex[:4]}"})
        if perms:
            await call("POST", f"/roles/{R}/permissions", json={"permission_id": perms[0]["id"]})
            await call("DELETE", f"/roles/{R}/permissions/{perms[0]['id']}")
        await call("POST", "/roles/assign", json={"user_id": str(mate_id), "role_id": R})
        await call("POST", "/roles/revoke", json={"user_id": str(mate_id), "role_id": R})
        parent = await call("POST", "/roles", json={"name": f"lead-{uuid.uuid4().hex[:4]}", "description": ""})
        if parent:
            await call("PUT", f"/roles/{R}/parent", json={"parent_role_id": parent["id"]})
            await call("PUT", f"/roles/{R}/parent", json={"parent_role_id": None})
        await call("DELETE", f"/roles/{R}")
    team = await call("POST", "/teams", json={"name": "Support"})
    sub = await call("POST", "/teams", json={"name": "Night shift"})
    if team and sub:
        await call("PUT", f"/teams/{sub['id']}/parent", json={"parent_team_id": team["id"]})
        await call("POST", f"/teams/{team['id']}/members", json={"user_id": str(mate_id), "team_role": "member"}, label="(add)")
        await call("PATCH", f"/teams/{team['id']}/members/{mate_id}", json={"team_role": "lead"})
        await call("DELETE", f"/teams/{team['id']}/members/{mate_id}")
    await call("PUT", f"/organizations/{org}/settings", json={"settings": {"locale": "ar"}})
    await call("PUT", "/users/me/preferences", json={"preferences": {"language": "ar"}})

    assert not call.failures and not mate_call.failures, "Endpoints that failed:\n" + "\n".join(
        call.failures + mate_call.failures
    )


async def test_another_organization_can_never_read_or_change_these_things(http_env) -> None:
    a = await http_env.create_tenant("own")
    await _seed_and_owner(http_env, a)
    mate = await _add_member(http_env, a, "mate")
    call = Caller(http_env.client, http_env.bearer(await http_env.login_ok(a)))
    w = await _build_world(call, a.org_id, a.user.id, mate.id)
    assert not call.failures, call.failures
    rival = await http_env.create_tenant("rival")
    await _seed_and_owner(http_env, rival)
    rival_h = http_env.bearer(await http_env.login_ok(rival))

    ids = {
        "workspace_id": w["ws"], "project_id": w["project"], "task_id": w["t1"], "board_id": w["board"],
        "column_id": w["col1"], "card_id": w["card1"], "label_id": w["label"], "workflow_id": w["wf"],
        "state_id": w["s1"], "transition_id": w["tr"], "order_id": w["order"], "org_id": str(a.org_id),
        "user_id": str(mate.id), "depends_on_task_id": w["t2"], "related_task_id": w["t2"],
    }
    leaks = []
    for method, path in _api_routes():
        if _PUBLIC.match(path):
            continue
        names = re.findall(r"\{([^}]+)\}", path)
        if not names or any(n not in ids for n in names):
            continue
        concrete = path
        for n in names:
            concrete = concrete.replace("{" + n + "}", str(ids[n]))
        response = await http_env.client.request(method, concrete, json={}, headers=rival_h)
        if 200 <= response.status_code < 300:
            leaks.append(f"{method} {path} -> {response.status_code}")
    assert not leaks, "Another organization got a success:\n" + "\n".join(leaks)

    # And the owner's things are intact.
    project = await call("GET", f"/projects/{w['project']}")
    order = await call("GET", f"/organizations/{a.org_id}/orders/{w['order']}")
    assert project and project["name"] == "Launch" and order and order["payment_status"] == "pending"
