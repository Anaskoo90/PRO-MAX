# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Ticket priority and escalation over real HTTP.

- Staff set a ticket's priority; the ticket list filters by it and sorts by urgency.
- Staff escalate a ticket to another active member with a reason: that member gets an in-app
  notification and finds it under "escalated to me"; they (or a ticket manager) mark it handled.
- Plain members can't change priority, escalate, or clear someone else's escalation; members
  of another organization and closed tickets are refused. Every change is audit-logged.
"""

from __future__ import annotations

import pytest
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)


async def _login(http_env, tenant, user) -> dict:
    response = await http_env.client.post(
        f"{API}/auth/login", json={"org_slug": tenant.slug, "email": str(user.email), "password": PASSWORD})
    assert response.status_code == 200, response.text
    return http_env.bearer(response.json())


async def _setup(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    return tenant, owner, guild


async def test_priority_is_set_filtered_and_sorted_by_urgency(http_env) -> None:
    tenant, owner, guild = await _setup(http_env, "prio")
    base = f"{API}/organizations/{tenant.org_id}/tickets"
    low, urgent, normal = [await make_ticket(DB, tenant.org_id, guild_id=guild) for _ in range(3)]

    for ticket, priority in ((low, "low"), (urgent, "urgent")):
        response = await http_env.client.put(f"{base}/{ticket.id}/priority", headers=owner, json={"priority": priority})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["priority"] == priority
    assert (await http_env.client.put(f"{base}/{low.id}/priority", headers=owner,
                                      json={"priority": "whenever"})).status_code == 422

    listed = (await http_env.client.get(f"{base}?sort=-priority", headers=owner)).json()["data"]
    assert [t["id"] for t in listed] == [str(urgent.id), str(normal.id), str(low.id)]
    assert [t["priority"] for t in listed] == ["urgent", "normal", "low"]
    only = (await http_env.client.get(f"{base}?priority=urgent", headers=owner)).json()["data"]
    assert [t["id"] for t in only] == [str(urgent.id)]

    member = await _login(http_env, tenant, await _add_member(http_env, tenant, "plain"))
    assert (await http_env.client.put(f"{base}/{low.id}/priority", headers=member,
                                      json={"priority": "high"})).status_code == 403
    other_tenant, other_owner, _ = await _setup(http_env, "prio-other")
    assert (await http_env.client.put(f"{base}/{low.id}/priority", headers=other_owner,
                                      json={"priority": "high"})).status_code == 403

    assert (await http_env.client.post(f"{base}/{low.id}/close", headers=owner, json={})).status_code == 200
    closed = await http_env.client.put(f"{base}/{low.id}/priority", headers=owner, json={"priority": "high"})
    assert closed.status_code == 422 and closed.json()["message"] == "This ticket is closed"

    audit = (await http_env.client.get(f"{API}/organizations/{tenant.org_id}/audit-logs?page_size=100",
                                       headers=owner)).json()["data"]
    assert sum(1 for e in audit if e["action"] == "ticket_priority_changed") == 2


async def test_escalating_notifies_the_member_who_then_marks_it_handled(http_env) -> None:
    tenant, owner, guild = await _setup(http_env, "esc")
    base = f"{API}/organizations/{tenant.org_id}/tickets"
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    lead_user = await _add_member(http_env, tenant, "Lead")
    lead = await _login(http_env, tenant, lead_user)
    url = f"{base}/{ticket.id}/escalation"

    assert (await http_env.client.post(url, headers=owner,
                                       json={"to_user_id": str(tenant.user.id), "reason": "me"})).status_code == 422
    other_tenant, _, _ = await _setup(http_env, "esc-other")
    stranger = await http_env.client.post(url, headers=owner,
                                          json={"to_user_id": str(other_tenant.user.id), "reason": "help"})
    assert stranger.status_code == 422 and "active member" in stranger.json()["message"]
    assert (await http_env.client.post(url, headers=lead,
                                       json={"to_user_id": str(tenant.user.id), "reason": "x"})).status_code == 403

    response = await http_env.client.post(url, headers=owner,
                                          json={"to_user_id": str(lead_user.id), "reason": "  Refund over limit "})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["escalated_to_user_id"] == str(lead_user.id)
    assert data["escalated_by_user_id"] == str(tenant.user.id)
    assert data["escalation_reason"] == "Refund over limit" and data["escalated_at"]

    inbox = (await http_env.client.get(f"{API}/users/me/notifications", headers=lead)).json()["data"]
    assert [n["subject"] for n in inbox] == [f"esc escalated ticket #{ticket.ticket_number} to you"]
    assert "Refund over limit" in inbox[0]["body"]

    mine = (await http_env.client.get(f"{base}?escalated_to=me", headers=lead)).json()["data"]
    assert [t["id"] for t in mine] == [str(ticket.id)]
    assert (await http_env.client.get(f"{base}?escalated_to=me", headers=owner)).json()["data"] == []
    assert [t["id"] for t in (await http_env.client.get(f"{base}?escalated=true", headers=owner)).json()["data"]] \
        == [str(ticket.id)]

    bystander = await _login(http_env, tenant, await _add_member(http_env, tenant, "bystander"))
    assert (await http_env.client.delete(url, headers=bystander)).status_code == 403
    cleared = await http_env.client.delete(url, headers=lead)  # a plain member, but it was escalated to them
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["escalated_at"] is None
    assert (await http_env.client.delete(url, headers=owner)).status_code == 422  # nothing to clear

    again = await http_env.client.post(url, headers=owner, json={"to_user_id": str(lead_user.id), "reason": "again"})
    assert again.status_code == 200
    assert (await http_env.client.delete(url, headers=owner)).status_code == 200  # a ticket manager may too

    audit = (await http_env.client.get(f"{API}/organizations/{tenant.org_id}/audit-logs?page_size=100",
                                       headers=owner)).json()["data"]
    actions = [e["action"] for e in audit]
    assert actions.count("ticket_escalated") == 2 and actions.count("ticket_escalation_cleared") == 2
