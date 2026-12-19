# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Tenant isolation over every API route, over real HTTP, with real data of every kind.

Organization A gets one of everything (workspace, project, tasks, board, sprint, swimlane,
workflow pieces, approval, template, role, team, invitation, comment, task link, order and
payment, Discord server link, ticket category, ticket, message, attachment, shift, leave,
session, notification). A rival organization's owner then calls every route that takes one of
A's IDs, two ways:

- with A's organization ID in the path, and
- with the rival's own organization ID and A's resource IDs (the classic IDOR attempt),

each with a request body that passes validation (generated from the API schema, or written
below), so the answer shows the permission check itself. Every answer must be 403 or 404.

Every route that takes an ID must be covered, or listed in _NOT_SWEPT with the reason, so a
new route fails this test until someone decides how its isolation is checked.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

import pytest

from app.main import app
from app.platform_core.configuration.settings import get_settings
from tests.api_sweep.test_endpoint_sweep_http import _PUBLIC, Caller, _add_member, _api_routes, _build_world, _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)

# Routes taking an ID that this sweep does not call, and why their boundary holds.
_NOT_SWEPT = {
    ("DELETE", "/api/v1/users/me/trusted-devices/{device_id}"):
        "self-scoped: removes only the caller's own trusted device (identity tests); needs an MFA device",
    ("PUT", "/api/v1/discord/guilds/{discord_guild_id}/member-names"):
        "bot-secret route: no user session reaches it; guild ownership checked in the bot route tests",
    ("POST", "/api/v1/discord/guilds/{discord_guild_id}/ticket-panels"):
        "bot-secret route: no user session reaches it; test_ticket_panels_http checks the server link",
    ("GET", "/api/v1/discord/guilds/{discord_guild_id}/active-tickets"):
        "bot-secret route: no user session reaches it; guild ownership checked in the bot route tests",
    ("POST", "/api/v1/discord/reply-deliveries/{message_id}/sent"):
        "bot-secret route: test_reply_delivery_http checks the server link",
    ("POST", "/api/v1/discord/reply-deliveries/{message_id}/failed"):
        "bot-secret route: test_reply_delivery_http checks the server link",
}

# Bodies the schema-based generator can't make valid (patterns, cross-field rules).
_BODIES: dict[tuple[str, str], object] = {
    ("POST", "/api/v1/projects/{project_id}/labels"): {"name": "Bug", "color": "#FF0000"},
    ("PUT", "/api/v1/columns/{column_id}/color"): {"color": "#3366FF"},
    ("PUT", "/api/v1/organizations/{org_id}/commissions/rules/{user_id}"): {"kind": "percent", "value": "10"},
    ("POST", "/api/v1/organizations/{org_id}/commissions/approvals"): {"user_id": None, "month": "2026-12"},
    ("PATCH", "/api/v1/organizations/{org_id}/ticket-categories/{category_id}"): {"name": "Refunds"},
    ("POST", "/api/v1/organizations/{org_id}/ai/completions"): {"messages": [{"role": "user", "content": "hi"}]},
}
# Required query parameters the generator can't guess.
_QUERY = {"month": "2026-12", "ids": "1", "discord_guild_id": "1"}


def _resolve(schema: dict, spec: dict) -> dict:
    while "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
    return schema


def _example(schema: dict, spec: dict, ids: dict, depth: int = 0):
    schema = _resolve(schema, spec)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [o for o in schema[key] if _resolve(o, spec).get("type") != "null"]
            return _example(options[0], spec, ids, depth) if options else None
    if "allOf" in schema:
        return _example(schema["allOf"][0], spec, ids, depth)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "default" in schema and schema["default"] is not None and depth > 0:
        return schema["default"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {name: _example(props[name], spec, ids, depth + 1) for name in schema.get("required", [])
                if name in props}
    if kind == "array":
        return []
    if kind == "integer":
        return max(int(schema.get("minimum", 1)), 1)
    if kind == "number":
        return max(float(schema.get("minimum", 1)), 1)
    if kind == "boolean":
        return True
    fmt = schema.get("format")
    if fmt == "uuid":
        return ids["task_id"]
    if fmt == "date-time":
        return "2030-01-01T00:00:00Z"
    if fmt == "date":
        return "2030-01-01"
    if fmt == "email":
        return "someone@example.com"
    if schema.get("pattern") == r"^([01]\d|2[0-3]):[0-5]\d$":
        return "09:00"
    if schema.get("pattern") == r"^[0-9]+$":
        return "1"
    return "x" * max(int(schema.get("minLength", 1)), 1)


def _request_kwargs(method: str, path: str, spec: dict, ids: dict) -> dict:
    operation = spec["paths"][path][method.lower()]
    params = {
        p["name"]: _QUERY.get(p["name"]) or _example(p.get("schema", {}), spec, ids)
        for p in operation.get("parameters", []) if p.get("in") == "query" and p.get("required")
    }
    kwargs = _body_kwargs(method, path, operation, spec, ids)
    return {**kwargs, "params": params} if params else kwargs


def _body_kwargs(method: str, path: str, operation: dict, spec: dict, ids: dict) -> dict:
    if (method, path) in _BODIES:
        body = _BODIES[(method, path)]
        if isinstance(body, dict) and "user_id" in body and body["user_id"] is None:
            body = {**body, "user_id": ids["user_id"]}
        return {"json": body}
    content = operation.get("requestBody", {}).get("content", {})
    if "multipart/form-data" in content:
        return {"files": {"file": ("note.txt", b"hello", "text/plain")}}
    if "application/json" in content:
        return {"json": _example(content["application/json"]["schema"], spec, ids)}
    return {}


async def _world(http_env, call: Caller, a, mate, mate_call: Caller) -> dict:
    org = a.org_id
    w = await _build_world(call, org, a.user.id, mate.id)
    ids = {
        "workspace_id": w["ws"], "project_id": w["project"], "task_id": w["t1"], "board_id": w["board"],
        "column_id": w["col1"], "card_id": w["card1"], "label_id": w["label"], "workflow_id": w["wf"],
        "state_id": w["s1"], "transition_id": w["tr"], "order_id": w["order"], "org_id": str(org),
        "user_id": str(mate.id), "depends_on_task_id": w["t2"], "related_task_id": w["t2"],
    }
    B, TR = w["board"], w["tr"]
    ids["sprint_id"] = (await call("POST", f"/boards/{B}/sprints", json={"name": "Sprint"}))["id"]
    await call("POST", f"/boards/{B}/swimlane-strategy", json={"strategy": "custom"})
    ids["swimlane_id"] = (await call("POST", f"/boards/{B}/swimlanes", json={"name": "Lane"}))["id"]
    ids["condition_id"] = (await call("POST", f"/transitions/{TR}/conditions", json={
        "condition_type": "priority", "operator": "equals", "value": "high"}))["id"]
    ids["action_id"] = (await call("POST", f"/transitions/{TR}/actions", json={
        "action_type": "create_activity_log", "config": {"message": "x"}}))["id"]
    ids["item_id"] = (await call("POST", f"/transitions/{TR}/checklist-items", json={"label": "Check"}))["id"]
    ids["rule_id"] = (await call("POST", f"/transitions/{TR}/rules", json={
        "rule_type": "required_approval", "config": {}}))["id"]
    # An approval needs someone other than the requester who can decide it.
    await call("POST", f"/projects/{w['project']}/members/invite", json={"email": mate.email.value, "role": "contributor"})
    await mate_call("POST", f"/projects/{w['project']}/members/accept")
    await call("POST", f"/workflows/{w['wf']}/enroll", json={"task_id": w["t1"]})
    ids["approval_id"] = (await call("POST", f"/transitions/{TR}/approvals", json={"task_id": w["t1"]}))["id"]
    ids["template_id"] = (await call("POST", "/project-templates/import", json={"data": {
        "name": "Tpl", "description": "", "default_settings": {}, "default_metadata": {},
        "default_visibility": "workspace"}}))["id"]
    ids["role_id"] = (await call("POST", "/roles", json={"name": f"agents-{uuid.uuid4().hex[:4]}", "description": ""}))["id"]
    ids["permission_id"] = (await call("GET", "/permissions"))[0]["id"]
    ids["team_id"] = (await call("POST", "/teams", json={"name": "Support"}))["id"]
    await call("POST", f"/teams/{ids['team_id']}/members", json={"user_id": str(mate.id), "team_role": "member"})
    ids["comment_id"] = (await call("POST", f"/tasks/{w['t1']}/comments", json={"body": "Hi"}))["id"]
    ids["link_id"] = (await call("POST", f"/tasks/{w['t1']}/links", json={"kind": "order", "target_id": w["order"]}))["id"]
    member_role = next(r for r in await call("GET", f"/organizations/{org}/roles") if r["name"] == "member")
    ids["invitation_id"] = (await call("POST", f"/organizations/{org}/invitations", json={
        "email": f"new-{uuid.uuid4().hex[:6]}@example.com", "role_id": member_role["id"]}))["id"]
    ids["session_id"] = (await call("GET", "/auth/sessions"))[0]["id"]

    guild = await link_guild(DB, org, a.user.id)
    ids["discord_guild_id"] = guild
    ids["guild_link_id"] = next(g["id"] for g in await call("GET", f"/organizations/{org}/discord/guild-links")
                                if g["discord_guild_id"] == guild)
    ids["category_id"] = (await call("POST", f"/organizations/{org}/ticket-categories", json={
        "discord_guild_id": guild, "name": "Billing", "discord_category_channel_id": "123"}))["id"]
    customer = str(10**17 + uuid.uuid4().int % 10**17)  # this organization's own customer
    ticket = await make_ticket(DB, org, guild_id=guild, opener_discord_user_id=customer)
    ids["ticket_id"] = str(ticket.id)
    ids["discord_user_id"] = customer
    T = f"/organizations/{org}/tickets/{ticket.id}"
    ids["message_id"] = (await call("POST", f"{T}/messages", json={"body": "Hello"}))["id"]
    upload = await http_env.client.post(API + f"{T}/attachments", headers=call.headers,
                                        files={"file": ("note.txt", b"hello", "text/plain")})
    assert upload.status_code == 201, upload.text
    ids["attachment_id"] = upload.json()["data"]["id"]
    paid = await call("POST", f"/organizations/{org}/orders/{w['order']}/payments", json={"amount": "1", "method": "cash"})
    ids["payment_id"] = paid["payment"]["id"]
    ids["shift_id"] = (await call("POST", f"/organizations/{org}/shifts", json={
        "user_id": str(mate.id), "weekday": 0, "start_time": "09:00", "end_time": "17:00"}))["id"]
    soon = date.today() + timedelta(days=30)
    ids["leave_id"] = (await mate_call("POST", f"/organizations/{org}/leave-requests", json={
        "start_date": soon.isoformat(), "end_date": soon.isoformat(), "reason": "trip"}))["id"]
    await call("POST", f"{T}/escalation", json={"to_user_id": str(mate.id), "reason": "please"})
    ids["notification_id"] = (await mate_call("GET", "/users/me/notifications"))[0]["id"]
    return ids


async def test_a_rival_organization_gets_403_or_404_on_every_route_taking_our_ids(http_env) -> None:
    a = await http_env.create_tenant("iso")
    await _seed_and_owner(http_env, a)
    mate = await _add_member(http_env, a, "mate")
    call = Caller(http_env.client, http_env.bearer(await http_env.login_ok(a)))
    mate_tokens = await http_env.login_ok(type(a)(org_id=a.org_id, slug=a.slug, user=mate, email=mate.email.value))
    mate_call = Caller(http_env.client, http_env.bearer(mate_tokens))
    ids = await _world(http_env, call, a, mate, mate_call)
    assert not call.failures and not mate_call.failures, call.failures + mate_call.failures

    rival = await http_env.create_tenant("iso-rival")
    await _seed_and_owner(http_env, rival)
    rival_h = http_env.bearer(await http_env.login_ok(rival))
    spec = app.openapi()

    swept, leaks, unproven, uncovered, crashes = 0, [], [], [], []
    for method, path in _api_routes():
        names = re.findall(r"\{([^}]+)\}", path)
        if _PUBLIC.match(path) or not names:
            continue
        if (method, path) in _NOT_SWEPT:
            continue
        if any(n not in ids for n in names):
            uncovered.append(f"{method} {path}")
            continue
        # With the rival's own organization ID too, when the path also names one of A's things
        # (a path naming only an organization is the rival's own organization then).
        idor = "org_id" in names and len(names) > 1
        variants = [ids] + ([{**ids, "org_id": str(rival.org_id)}] if idor else [])
        for values in variants:
            concrete = path
            for n in names:
                concrete = concrete.replace("{" + n + "}", str(values[n]))
            kwargs = _request_kwargs(method, path, spec, ids)
            label = f"{method} {path}" + (" [rival org id]" if values is not ids else "")
            try:
                response = await http_env.client.request(method, concrete, headers=rival_h, **kwargs)
            except Exception as exc:  # noqa: BLE001 - an error inside the app: report it with the rest
                crashes.append(f"{label}: {type(exc).__name__}: {exc}")
                continue
            swept += 1
            if 200 <= response.status_code < 300:
                leaks.append(f"{label} -> {response.status_code}: {response.text[:150]}")
            elif response.status_code not in (403, 404):
                unproven.append(f"{label} -> {response.status_code}: {response.text[:150]}")

    routes = set(_api_routes())
    stale = [f"{m} {p}" for m, p in _NOT_SWEPT if (m, p) not in routes]
    assert not leaks, "Another organization got a success:\n" + "\n".join(leaks)
    assert not crashes, "Errors inside the app (bad input should be a 422):\n" + "\n".join(crashes)
    assert not uncovered, "Routes taking an ID that nobody checks (add them to the world or _NOT_SWEPT):\n" + \
        "\n".join(uncovered)
    assert not unproven, "Refused for another reason, so the permission check wasn't reached:\n" + "\n".join(unproven)
    assert not stale, f"_NOT_SWEPT lists routes that no longer exist: {stale}"
    assert swept > 250
    # The rival was refused for the right reason, not because its own session or org broke.
    still = await http_env.client.get(f"{API}/organizations/{rival.org_id}", headers=rival_h)
    assert still.status_code == 200 and still.json()["data"]["status"] == "active", still.text

    # A's things are intact after all that.
    org = a.org_id
    ticket = await call("GET", f"/organizations/{org}/tickets/{ids['ticket_id']}")
    order = await call("GET", f"/organizations/{org}/orders/{ids['order_id']}")
    assert ticket["status"] == "open" and ticket["escalated_to_user_id"] == str(mate.id)
    assert order["amount_paid"] == "1.00"
    assert len(await call("GET", f"/organizations/{org}/shifts")) == 1
    assert [s for s in await call("GET", "/auth/sessions") if s["id"] == ids["session_id"]]
    assert not call.failures, call.failures


# What only managers may do: a plain member of the same organization gets 403 on each.
_MANAGER_ONLY = [
    ("PATCH", "/organizations/{org_id}"), ("PUT", "/organizations/{org_id}/settings"),
    ("POST", "/organizations/{org_id}/suspend"), ("POST", "/organizations/{org_id}/reactivate"),
    ("POST", "/organizations/{org_id}/transfer-ownership"), ("GET", "/organizations/{org_id}/audit-logs"),
    ("POST", "/organizations/{org_id}/invitations"), ("GET", "/organizations/{org_id}/invitations"),
    ("DELETE", "/organizations/{org_id}/invitations/{invitation_id}"),
    ("POST", "/roles"), ("PATCH", "/roles/{role_id}"), ("DELETE", "/roles/{role_id}"),
    ("PUT", "/roles/{role_id}/parent"), ("POST", "/roles/{role_id}/permissions"),
    ("DELETE", "/roles/{role_id}/permissions/{permission_id}"), ("POST", "/roles/assign"), ("POST", "/roles/revoke"),
    ("POST", "/teams"), ("PATCH", "/teams/{team_id}"), ("DELETE", "/teams/{team_id}"), ("PUT", "/teams/{team_id}/parent"),
    ("POST", "/users/{user_id}/suspend"), ("POST", "/users/{user_id}/reactivate"),
    ("POST", "/workspaces"), ("PATCH", "/workspaces/{workspace_id}"), ("PUT", "/workspaces/{workspace_id}/settings"),
    ("POST", "/workspaces/{workspace_id}/archive"), ("POST", "/workspaces/{workspace_id}/members"),
    ("DELETE", "/workspaces/{workspace_id}/members/{user_id}"),
    ("PATCH", "/projects/{project_id}"), ("DELETE", "/projects/{project_id}"), ("POST", "/projects/{project_id}/archive"),
    ("POST", "/projects/{project_id}/members/invite"), ("DELETE", "/projects/{project_id}/members/{user_id}"),
    ("PUT", "/projects/{project_id}/settings"), ("PUT", "/projects/{project_id}/workflow"),
    ("POST", "/project-templates"), ("PATCH", "/project-templates/{template_id}"),
    ("DELETE", "/project-templates/{template_id}"),
    ("POST", "/organizations/{org_id}/discord/setup-token"), ("GET", "/organizations/{org_id}/discord/guild-links"),
    ("DELETE", "/organizations/{org_id}/discord/guild-links/{guild_link_id}"),
    ("DELETE", "/organizations/{org_id}/discord/member-links/{user_id}"),
    ("POST", "/organizations/{org_id}/ticket-categories"),
    ("PATCH", "/organizations/{org_id}/ticket-categories/{category_id}"),
    ("PUT", "/organizations/{org_id}/commissions/rules/{user_id}"),
    ("DELETE", "/organizations/{org_id}/commissions/rules/{user_id}"),
    ("POST", "/organizations/{org_id}/commissions/approvals"),
    ("POST", "/organizations/{org_id}/shifts"), ("DELETE", "/organizations/{org_id}/shifts/{shift_id}"),
    ("POST", "/organizations/{org_id}/leave-requests/{leave_id}/decide"),
    ("PUT", "/organizations/{org_id}/staff/auto-assign"), ("POST", "/organizations/{org_id}/staff/auto-assign/run"),
    ("GET", "/organizations/{org_id}/ops/status"), ("GET", "/organizations/{org_id}/reports/monthly"),
    ("POST", "/organizations/{org_id}/orders/{order_id}/payments/{payment_id}/void"),
    # Staff actions (ticket:claim), which a plain member doesn't have.
    ("POST", "/organizations/{org_id}/tickets/{ticket_id}/claim"),
    ("POST", "/organizations/{org_id}/tickets/{ticket_id}/close"),
    ("POST", "/organizations/{org_id}/tickets/{ticket_id}/resolve"),
    ("PUT", "/organizations/{org_id}/tickets/{ticket_id}/priority"),
    ("POST", "/organizations/{org_id}/tickets/{ticket_id}/escalation"),
]

# Everyday work a plain member may do.
_MEMBER_CAN = [
    ("GET", "/organizations/{org_id}/tickets"), ("GET", "/organizations/{org_id}/tickets/{ticket_id}"),
    ("GET", "/organizations/{org_id}/tickets/{ticket_id}/timeline"),
    ("POST", "/organizations/{org_id}/tickets/{ticket_id}/messages"),
    ("GET", "/organizations/{org_id}/orders/{order_id}/payments"),
    ("POST", "/organizations/{org_id}/orders/{order_id}/payments"),
    ("GET", "/organizations/{org_id}/commissions/statements"), ("GET", "/organizations/{org_id}/shifts"),
    ("POST", "/organizations/{org_id}/leave-requests"), ("POST", "/organizations/{org_id}/discord/member-link-code"),
    ("GET", "/organizations/{org_id}/members"), ("POST", "/projects/{project_id}/tasks"),
    ("GET", "/organizations/{org_id}/customers"), ("GET", "/organizations/{org_id}/customers/{discord_user_id}"),
]


async def test_a_plain_member_is_refused_every_manager_action_and_keeps_everyday_work(http_env) -> None:
    a = await http_env.create_tenant("rbac")
    await _seed_and_owner(http_env, a)
    mate = await _add_member(http_env, a, "mate")
    call = Caller(http_env.client, http_env.bearer(await http_env.login_ok(a)))
    mate_h = http_env.bearer(await http_env.login_ok(type(a)(org_id=a.org_id, slug=a.slug, user=mate, email=mate.email.value)))
    ids = await _world(http_env, call, a, mate, Caller(http_env.client, mate_h))
    assert not call.failures, call.failures
    other = await _add_member(http_env, a, "other")
    ids = {**ids, "user_id": str(other.id)}  # acting on a teammate, not on themselves
    spec = app.openapi()
    routes = set(_api_routes())

    def concrete(path: str) -> str:
        for name in re.findall(r"\{([^}]+)\}", path):
            path = path.replace("{" + name + "}", str(ids[name]))
        return path

    wrong = []
    for method, path in _MANAGER_ONLY + _MEMBER_CAN:
        full = "/api/v1" + path
        assert (method, full) in routes, f"{method} {full} is not a route any more"
        kwargs = _request_kwargs(method, full, spec, ids)
        if (method, path) == ("POST", "/organizations/{org_id}/orders/{order_id}/payments"):
            kwargs = {"json": {"amount": "1", "method": "cash"}}
        if (method, path) == ("POST", "/organizations/{org_id}/leave-requests"):
            later = date.today() + timedelta(days=60)
            kwargs = {"json": {"start_date": later.isoformat(), "end_date": later.isoformat(), "reason": "x"}}
        response = await http_env.client.request(method, API + concrete(path), headers=mate_h, **kwargs)
        expected_ok = (method, path) in _MEMBER_CAN
        if expected_ok != (200 <= response.status_code < 300) or (not expected_ok and response.status_code != 403):
            wrong.append(f"{method} {path} -> {response.status_code}: {response.text[:120]}")
    assert not wrong, "A plain member's answers differ from the role matrix:\n" + "\n".join(wrong)

    # An admin manages the organization but can't give it away: that is the owner's alone.
    admin = await _add_member(http_env, a, "admin")
    admin_role = next(r for r in await call("GET", f"/organizations/{a.org_id}/roles") if r["name"] == "org_admin")
    await call("POST", "/roles/assign", json={"user_id": str(admin.id), "role_id": admin_role["id"]})
    admin_h = http_env.bearer(await http_env.login_ok(type(a)(org_id=a.org_id, slug=a.slug, user=admin, email=admin.email.value)))
    give = await http_env.client.post(API + f"/organizations/{a.org_id}/transfer-ownership", headers=admin_h,
                                      json={"new_owner_user_id": str(other.id)})
    assert give.status_code == 403, give.text
    manage = await http_env.client.put(API + f"/organizations/{a.org_id}/staff/auto-assign", headers=admin_h,
                                       json={"enabled": True})
    assert manage.status_code == 200, manage.text
    assert not call.failures, call.failures
