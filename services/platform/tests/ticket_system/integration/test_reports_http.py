# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""The monthly report over real HTTP and a real database.

- Staff activity: tickets closed (with average time to close), resolved and currently held, per
  Discord user; tickets of another organization never count.
- Revenue: payments and refunds recorded this month per currency (the payments ledger).
- Commissions owed: from the month's statement, with its approval state.
- Managers only: a plain member gets 403; a malformed month 422.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.main import discord_integration_module
from app.platform_core.configuration.settings import get_settings

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)
from tests.mvp_harness import link_guild, make_ticket

pytestmark = pytest.mark.asyncio(loop_scope="session")

DB = str(get_settings().database_url)
MO, SARA = "900000000000000101", "900000000000000102"
MONTH = datetime.now(UTC).strftime("%Y-%m")


def _bot() -> dict:
    return {"X-GuildDesk-Bot-Secret": discord_integration_module._settings.bot_service_secret}


async def _owner(http_env, tag: str):
    tenant = await http_env.create_tenant(tag)
    await _seed_and_owner(http_env, tenant)
    return tenant, http_env.bearer(await http_env.login_ok(tenant))


async def test_monthly_report_counts_staff_revenue_and_commissions(http_env) -> None:
    tenant, headers = await _owner(http_env, "report")
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    tickets = [await make_ticket(DB, tenant.org_id, guild_id=guild) for _ in range(4)]
    bot = lambda path, body=None: http_env.client.post(f"{API}/discord/tickets/{path}", json=body, headers=_bot())  # noqa: E731
    # Mo closes two tickets; Sara resolves one and is holding another.
    for t in tickets[:2]:
        assert (await bot(f"{t.id}/close", {"closed_by_discord_user_id": MO})).status_code == 200
    assert (await bot(f"{tickets[2].id}/resolve", {"resolved_by_discord_user_id": SARA})).status_code == 200
    assert (await bot(f"{tickets[3].id}/claim", {"claimant_discord_user_id": SARA})).status_code == 200
    # Another organization's activity must not appear.
    other, _ = await _owner(http_env, "report-other")
    other_guild = await link_guild(DB, other.org_id, other.user.id)
    stranger = await make_ticket(DB, other.org_id, guild_id=other_guild)
    await bot(f"{stranger.id}/close", {"closed_by_discord_user_id": "900000000000000999"})

    orders = f"{API}/organizations/{tenant.org_id}/orders"
    rule = await http_env.client.put(
        f"{API}/organizations/{tenant.org_id}/commissions/rules/{tenant.user.id}",
        json={"kind": "percent", "value": "10"}, headers=headers)
    assert rule.status_code == 200, rule.text
    for amount, currency, final in (("100", "EGP", "received"), ("50", "EGP", "received"),
                                    ("20", "USD", "received"), ("30", "EGP", "refunded"), ("70", "EGP", None)):
        created = await http_env.client.post(orders, json={"title": "Item", "amount": amount, "currency": currency,
                                                           "assignee_user_id": str(tenant.user.id)}, headers=headers)
        assert created.status_code == 201, created.text
        oid = created.json()["data"]["id"]
        if final:
            assert (await http_env.client.patch(f"{orders}/{oid}", json={"payment_status": "received"},
                                                headers=headers)).status_code == 200
        if final == "refunded":
            assert (await http_env.client.patch(f"{orders}/{oid}", json={"payment_status": "refunded"},
                                                headers=headers)).status_code == 200
        if final is None:  # part of the price only
            partial = await http_env.client.post(f"{orders}/{oid}/payments", headers=headers,
                                                 json={"amount": "20", "method": "wallet"})
            assert partial.status_code == 201, partial.text

    response = await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/reports/monthly?month={MONTH}", headers=headers)
    assert response.status_code == 200, response.text
    report = response.json()["data"]

    assert report["tickets"] == {"opened": 4, "closed": 2, "open_now": 2}
    staff = {s["discord_user_id"]: s for s in report["staff"]}
    assert set(staff) == {MO, SARA}
    assert staff[MO]["closed"] == 2 and staff[MO]["avg_hours_to_close"] is not None
    assert staff[SARA] | {} == {"discord_user_id": SARA, "user_id": None, "closed": 0, "resolved": 1,
                                "open_now": 1, "avg_hours_to_close": None}
    # EGP: 100 + 50 + 30 (later refunded) + 20 of a 70 order; USD: 20.
    assert report["revenue"] == [
        {"currency": "EGP", "payments": 4, "received": "200.00", "refunds": 1, "refunded": "30.00", "net": "170.00"},
        {"currency": "USD", "payments": 1, "received": "20.00", "refunds": 0, "refunded": "0.00", "net": "20.00"},
    ]
    owed = {c["user_id"]: c for c in report["commissions"]}
    assert owed[str(tenant.user.id)]["totals"] == {"EGP": "17.00", "USD": "2.00"}  # 10% of what stayed paid
    assert owed[str(tenant.user.id)]["approved"] is False


async def test_a_ticket_closed_then_reopened_still_counts_as_closed_that_month(http_env) -> None:
    tenant, headers = await _owner(http_env, "report-reopen")
    guild = await link_guild(DB, tenant.org_id, tenant.user.id)
    ticket = await make_ticket(DB, tenant.org_id, guild_id=guild)
    bot = lambda path, body=None: http_env.client.post(f"{API}/discord/tickets/{path}", json=body, headers=_bot())  # noqa: E731
    assert (await bot(f"{ticket.id}/close", {"closed_by_discord_user_id": MO})).status_code == 200
    reopened = await http_env.client.post(
        f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/reopen", headers=headers)
    assert reopened.status_code == 200, reopened.text
    assert (await bot(f"{ticket.id}/close", {"closed_by_discord_user_id": MO})).status_code == 200  # twice: one ticket

    report = (await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/reports/monthly?month={MONTH}", headers=headers)).json()["data"]
    assert report["tickets"]["closed"] == 1
    assert [(s["discord_user_id"], s["closed"]) for s in report["staff"]] == [(MO, 1)]

    await http_env.client.post(f"{API}/organizations/{tenant.org_id}/tickets/{ticket.id}/reopen", headers=headers)
    report = (await http_env.client.get(
        f"{API}/organizations/{tenant.org_id}/reports/monthly?month={MONTH}", headers=headers)).json()["data"]
    assert report["tickets"] == {"opened": 1, "closed": 1, "open_now": 1}  # closed this month, open again now
    assert report["staff"][0]["closed"] == 1


async def test_only_managers_see_reports_and_the_month_is_checked(http_env) -> None:
    tenant, headers = await _owner(http_env, "report-perm")
    member = await _add_member(http_env, tenant, "plain")
    login = await http_env.client.post(
        f"{API}/auth/login", json={"org_slug": tenant.slug, "email": str(member.email), "password": PASSWORD})
    url = f"{API}/organizations/{tenant.org_id}/reports/monthly"
    denied = await http_env.client.get(f"{url}?month={MONTH}", headers=http_env.bearer(login.json()))
    assert denied.status_code == 403, denied.text
    assert (await http_env.client.get(f"{url}?month=2026-13", headers=headers)).status_code == 422
    other, other_headers = await _owner(http_env, "report-x")
    assert (await http_env.client.get(f"{url}?month={MONTH}", headers=other_headers)).status_code == 403
    empty = await http_env.client.get(f"{url}?month={MONTH}", headers=headers)
    assert empty.json()["data"] == {"month": MONTH, "tickets": {"opened": 0, "closed": 0, "open_now": 0},
                                    "staff": [], "revenue": [], "commissions": []}
