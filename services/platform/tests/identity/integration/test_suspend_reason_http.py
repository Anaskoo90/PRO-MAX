# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""Suspending a member: the reason goes in the JSON body (a query string ends up in proxy
and access logs); the old `?reason=` form still works for one release; the reason is
recorded in the audit log either way."""

from __future__ import annotations

import pytest

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, http_env  # noqa: F401


async def _audit_reasons(http_env, org_id) -> list[str]:
    from sqlalchemy import text

    async with http_env.make_uow() as uow:
        rows = await uow.session.execute(text(
            "SELECT metadata->>'reason' FROM identity.audit_logs WHERE org_id = :org AND action = 'user_suspended'"
            " ORDER BY occurred_at"), {"org": org_id})
        return [r[0] for r in rows]


@pytest.mark.asyncio(loop_scope="session")
async def test_the_reason_travels_in_the_body(http_env) -> None:
    a = await http_env.create_tenant("suspend")
    await _seed_and_owner(http_env, a)
    owner_h = http_env.bearer(await http_env.login_ok(a))
    first, second = await _add_member(http_env, a, "first"), await _add_member(http_env, a, "second")
    post = http_env.client.post

    r = await post(f"{API}/users/{first.id}/suspend", json={"reason": "Spamming tickets"}, headers=owner_h)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "suspended"

    # Older clients: the query form still works (deprecated, removed next release).
    r = await post(f"{API}/users/{second.id}/suspend", params={"reason": "Old client"}, headers=owner_h)
    assert r.status_code == 200, r.text

    assert await _audit_reasons(http_env, a.org_id) == ["Spamming tickets", "Old client"]

    for bad in ({}, {"reason": ""}, {"reason": "x" * 501}):
        r = await post(f"{API}/users/{first.id}/suspend", json=bad, headers=owner_h)
        assert r.status_code == 422, (bad, r.status_code)
    r = await post(f"{API}/users/{first.id}/suspend", headers=owner_h)  # no reason anywhere
    assert r.status_code == 422


def test_the_query_parameter_is_marked_deprecated_in_the_api_docs() -> None:
    from app.main import app

    op = app.openapi()["paths"]["/api/v1/users/{user_id}/suspend"]["post"]
    reason = next(p for p in op["parameters"] if p["name"] == "reason")
    assert reason.get("deprecated") is True
    assert "requestBody" in op
