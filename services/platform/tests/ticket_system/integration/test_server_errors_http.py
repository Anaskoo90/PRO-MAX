# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Unexpected server errors over real HTTP: each 500 is recorded (type and route template only,
never what was sent), counted on the organization's System status, and 5 in 15 minutes alert
the owners once, with a notice when they stop. A recorder that fails never changes the response."""

from __future__ import annotations

import uuid
from datetime import timedelta

import httpx
import pytest
from app.main import app, ticket_system_module
from app.platform_core.errors import handlers
from app.platform_core.shared_kernel.utils import utcnow
from sqlalchemy import text

from tests.api_sweep.test_endpoint_sweep_http import _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BOOM = "/api/v1/organizations/{org_id}/__test_boom/{thing_id}"


class _Kaboom(RuntimeError):
    pass


async def _boom(org_id: str, thing_id: str, note: str = "") -> None:
    raise _Kaboom(f"leaked {note}")


@pytest.fixture
def boom_route():
    app.add_api_route(_BOOM, _boom, methods=["POST"])
    yield
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != _BOOM]


async def _call(org_id, note: str = "") -> int:
    # Its own client: the shared one re-raises app exceptions; this one returns the 500.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/api/v1/organizations/{org_id}/__test_boom/{uuid.uuid4()}",
                                     params={"note": note})
    return response.status_code


async def test_server_errors_are_recorded_counted_and_alerted(http_env, boom_route) -> None:
    tenant = await http_env.create_tenant("errors")
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    status_url = f"{API}/organizations/{tenant.org_id}/ops/status"
    monitor = ticket_system_module.ops_monitor_service

    async def status():
        return (await http_env.client.get(status_url, headers=owner)).json()["data"]

    async def subjects():
        inbox = await http_env.client.get(f"{API}/users/me/notifications?page_size=50", headers=owner)
        return [n["subject"] for n in inbox.json()["data"] if n["channel"] == "in_app"]

    assert (await status())["server_errors_last_day"] == 0
    assert await _call(tenant.org_id, note="card-4242") == 500

    async with ticket_system_module._uow_factory() as uow:  # what was kept
        row = (await uow.session.execute(text(
            "SELECT method, route, error_type, correlation_id FROM ticket_system.server_errors WHERE org_id = :o"),
            {"o": tenant.org_id})).one()
    assert row.method == "POST" and row.route == _BOOM
    assert row.error_type.endswith("test_server_errors_http._Kaboom")
    assert "4242" not in " ".join(str(v) for v in row)
    assert (await status())["server_errors_last_day"] == 1

    await monitor.check_all(now=utcnow())
    assert "GuildDesk: the server is failing requests" not in await subjects()  # one is not an incident

    for _ in range(4):
        assert await _call(tenant.org_id) == 500
    await monitor.check_all(now=utcnow())
    await monitor.check_all(now=utcnow())
    assert (await subjects()).count("GuildDesk: the server is failing requests") == 1
    assert "server_errors" in (await status())["open_alerts"]

    await monitor.check_all(now=utcnow() + timedelta(minutes=16))  # a quiet window clears it
    assert "GuildDesk: server errors have stopped" in await subjects()
    assert "server_errors" not in (await status())["open_alerts"]

    other = await http_env.create_tenant("errors-other")
    await _seed_and_owner(http_env, other)
    other_h = http_env.bearer(await http_env.login_ok(other))
    other_status = await http_env.client.get(f"{API}/organizations/{other.org_id}/ops/status", headers=other_h)
    assert other_status.json()["data"]["server_errors_last_day"] == 0  # never another organization's


async def test_a_failing_recorder_never_changes_the_response(boom_route) -> None:
    async def broken(request, exc) -> None:
        raise ConnectionError("database down")

    saved = handlers._server_error_recorder
    handlers.set_server_error_recorder(broken)
    try:
        assert await _call(uuid.uuid4()) == 500
    finally:
        handlers.set_server_error_recorder(saved)


async def test_old_errors_are_removed_after_30_days(http_env, boom_route) -> None:
    tenant = await http_env.create_tenant("errors-old")
    monitor = ticket_system_module.ops_monitor_service
    await monitor.record_server_error(org_id=tenant.org_id, method="GET", route="/x", error_type="E",
                                      correlation_id=None, now=utcnow() - timedelta(days=31))
    await monitor.check_all(now=utcnow())
    async with ticket_system_module._uow_factory() as uow:
        left = (await uow.session.execute(text(
            "SELECT count(*) FROM ticket_system.server_errors WHERE org_id = :o"), {"o": tenant.org_id})).scalar_one()
    assert left == 0
