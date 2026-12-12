# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""MVP ticket API over real HTTP and PostgreSQL: who may act, as whom, in which organization.

- A web caller can never attribute a ticket action to a Discord user (only the bot may).
- Malformed IDs answer 404 like unknown ones, never 500.
- Ticket categories can be renamed, deactivated and reactivated by `ticket:manage_categories`
  holders only, inside their own organization, with an audit record, and a deactivated category
  refuses new tickets.
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from app.platform_core.configuration.settings import get_settings
from sqlalchemy import text

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import Grants, link_guild, make_category, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)
STAFF = [("ticket", "read"), ("ticket", "claim"), ("ticket", "create")]
ADMIN = [*STAFF, ("ticket", "manage_categories")]


@pytest_asyncio.fixture(loop_scope="session")
async def grants(http_env):
    g = Grants(http_env)
    try:
        yield g
    finally:
        await g.cleanup()


@pytest.mark.parametrize(
    ("action", "body"),
    [
        ("claim", {"claimed_by_discord_user_id": "123456789012345678"}),
        ("close", {"closed_by_discord_user_id": "123456789012345678"}),
    ],
)
async def test_a_web_caller_cannot_act_as_a_discord_user(http_env, grants, action, body) -> None:
    tenant = await http_env.create_tenant("ident")
    headers = await grants.grant_and_login(tenant, STAFF)
    ticket = await make_ticket(DB, tenant.org_id)

    refused = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/{action}", json=body, headers=headers
    )
    assert refused.status_code == 403, refused.text

    as_self = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/{action}", json={}, headers=headers
    )
    assert as_self.status_code == 200, as_self.text
    data = as_self.json()["data"]
    if action == "claim":
        assert data["claimed_by_user_id"] == str(tenant.user.id)
        assert data["claimed_by_discord_user_id"] is None
    else:
        assert data["status"] == "closed"
        assert data["closed_by_discord_user_id"] is None


async def test_two_staff_claiming_at_once_produce_exactly_one_claim(http_env, grants) -> None:
    tenant = await http_env.create_tenant("race")
    first = await grants.grant_and_login(tenant, STAFF)
    other, other_email = await grants.add_member(tenant, "staff2")
    second = await grants.grant_and_login(tenant, STAFF, user=other, email=other_email)
    ticket = await make_ticket(DB, tenant.org_id)
    url = f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/claim"

    results = await asyncio.gather(
        http_env.client.post(url, json={}, headers=first), http_env.client.post(url, json={}, headers=second)
    )

    codes = sorted(r.status_code for r in results)
    assert codes[0] == 200 and codes[1] in (409, 422), [r.text for r in results]
    async with http_env.make_uow() as uow:
        claims = (
            await uow.session.execute(
                text(
                    "SELECT count(*) FROM ticket_system.audit_logs WHERE org_id = :o AND action = 'ticket_claimed'"
                ),
                {"o": tenant.org_id},
            )
        ).scalar_one()
    assert claims == 1


@pytest.mark.parametrize(
    "path",
    [
        "/members/not-a-uuid",
        "/tickets/not-a-uuid",
        "/tickets/not-a-uuid/messages",
        "/ticket-categories/not-a-uuid",
    ],
)
async def test_malformed_ids_answer_404_not_500(http_env, grants, path) -> None:
    tenant = await http_env.create_tenant("badid")
    headers = await grants.grant_and_login(tenant, ADMIN + [("user", "read")])
    url = f"{API}/organizations/{tenant.org_id}{path}"

    response = await http_env.client.get(url, headers=headers)

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"


async def test_categories_can_be_renamed_deactivated_and_reactivated_with_audit(http_env, grants) -> None:
    tenant = await http_env.create_tenant("cat")
    headers = await grants.grant_and_login(tenant, ADMIN)
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    category = await make_category(DB, tenant.org_id, guild)
    url = f"{API}/organizations/{tenant.org_id}/ticket-categories/{category.id}"

    renamed = await http_env.client.patch(url, json={"name": "  Payments "}, headers=headers)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["data"]["name"] == "Payments"

    off = await http_env.client.patch(url, json={"is_active": False}, headers=headers)
    assert off.status_code == 200 and off.json()["data"]["is_active"] is False

    listed = await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/ticket-categories",
        params={"discord_guild_id": guild}, headers=headers,
    )
    assert [c["id"] for c in listed.json()["data"]] == []
    listed_all = await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/ticket-categories",
        params={"discord_guild_id": guild, "include_inactive": "true"}, headers=headers,
    )
    assert [c["id"] for c in listed_all.json()["data"]] == [str(category.id)]

    on = await http_env.client.patch(url, json={"is_active": True}, headers=headers)
    assert on.status_code == 200 and on.json()["data"]["is_active"] is True

    async with http_env.make_uow() as uow:
        actions = (
            await uow.session.execute(
                text(
                    "SELECT count(*) FROM ticket_system.audit_logs "
                    "WHERE org_id = :o AND action = 'ticket_category_updated'"
                ),
                {"o": tenant.org_id},
            )
        ).scalar_one()
    assert actions == 3


async def test_a_deactivated_category_refuses_new_tickets(http_env, grants) -> None:
    tenant = await http_env.create_tenant("catoff")
    headers = await grants.grant_and_login(tenant, ADMIN)
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    category = await make_category(DB, tenant.org_id, guild)
    await http_env.client.patch(
        f"{API}/organizations/{tenant.org_id}/ticket-categories/{category.id}",
        json={"is_active": False}, headers=headers,
    )

    response = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets",
        json={"discord_guild_id": guild, "discord_channel_id": "777000000000000001", "title": "Help",
              "category_id": str(category.id)},
        headers=headers,
    )

    assert response.status_code == 404, response.text


async def test_category_update_needs_manage_categories(http_env, grants) -> None:
    tenant = await http_env.create_tenant("catperm")
    headers = await grants.grant_and_login(tenant, STAFF)
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    category = await make_category(DB, tenant.org_id, guild)

    response = await http_env.client.patch(
        f"{API}/organizations/{tenant.org_id}/ticket-categories/{category.id}",
        json={"name": "Hijacked"}, headers=headers,
    )

    assert response.status_code == 403, response.text


async def test_another_organizations_category_is_not_found(http_env, grants) -> None:
    owner = await http_env.create_tenant("cata")
    guild = await link_guild(DB, owner.org_id, owner.user.id)
    category = await make_category(DB, owner.org_id, guild)
    attacker = await http_env.create_tenant("catb")
    headers = await grants.grant_and_login(attacker, ADMIN)

    for org in (attacker.org_id, owner.org_id):
        response = await http_env.client.patch(
            f"{API}/organizations/{org}/ticket-categories/{category.id}", json={"name": "Stolen"}, headers=headers
        )
        assert response.status_code in (403, 404), response.text

    async with http_env.make_uow() as uow:
        name = (
            await uow.session.execute(
                text("SELECT name FROM ticket_system.ticket_categories WHERE id = :c"), {"c": category.id}
            )
        ).scalar_one()
    assert name == "Billing"


async def test_an_update_without_changes_is_rejected(http_env, grants) -> None:
    tenant = await http_env.create_tenant("catempty")
    headers = await grants.grant_and_login(tenant, ADMIN)
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    category = await make_category(DB, tenant.org_id, guild)

    response = await http_env.client.patch(
        f"{API}/organizations/{tenant.org_id}/ticket-categories/{category.id}", json={}, headers=headers
    )

    assert response.status_code == 422, response.text
