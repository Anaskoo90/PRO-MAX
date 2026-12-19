# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""The payments ledger over real HTTP and a real database, with known numbers."""

from __future__ import annotations

import pytest

from tests.api_sweep.test_endpoint_sweep_http import _add_member, _seed_and_owner
from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_payments_refunds_voids_and_the_commission_they_earn(http_env) -> None:
    tenant = await http_env.create_tenant("ledger")
    await _seed_and_owner(http_env, tenant)
    owner = http_env.bearer(await http_env.login_ok(tenant))
    mate = await _add_member(http_env, tenant, "Mate")
    org = f"{API}/organizations/{tenant.org_id}"

    async def ok(response, status=(200, 201)):
        assert response.status_code in status, response.text
        return response.json()["data"] if response.content else None

    await ok(await http_env.client.put(f"{org}/commissions/rules/{mate.id}", headers=owner,
                                       json={"kind": "percent", "value": "10"}))
    order = await ok(await http_env.client.post(f"{org}/orders", headers=owner, json={
        "title": "Logo", "amount": "1000", "currency": "EGP", "assignee_user_id": str(mate.id)}))
    pay = f"{org}/orders/{order['id']}/payments"

    first = await ok(await http_env.client.post(pay, headers=owner, json={
        "amount": "400", "method": "bank_transfer", "reference": "TRX-99"}))
    assert first["order"]["payment_status"] == "partially_paid"
    assert (first["order"]["amount_paid"], first["order"]["commission_amount"]) == ("400.00", "40.00")
    assert (first["payment"]["reference"], first["payment"]["commission_amount"]) == ("TRX-99", "40.00")

    too_much = await http_env.client.post(pay, headers=owner, json={"amount": "700", "method": "cash"})
    assert too_much.status_code == 422 and "left to pay" in too_much.json()["message"]
    assert (await http_env.client.post(pay, headers=owner, json={"amount": "1", "method": "cheque"})).status_code == 422

    second = await ok(await http_env.client.post(pay, headers=owner, json={"amount": "600", "method": "wallet"}))
    assert (second["order"]["payment_status"], second["order"]["commission_amount"]) == ("received", "100.00")
    refund = await ok(await http_env.client.post(pay, headers=owner, json={
        "kind": "refund", "amount": "250", "method": "wallet"}))
    assert (refund["order"]["amount_paid"], refund["order"]["commission_amount"]) == ("750.00", "75.00")
    assert refund["payment"]["commission_amount"] == "-25.00"

    voided = await ok(await http_env.client.post(f"{pay}/{refund['payment']['id']}/void", headers=owner))
    assert (voided["order"]["payment_status"], voided["order"]["commission_amount"]) == ("received", "100.00")
    assert voided["payment"]["voided_at"]

    ledger = await ok(await http_env.client.get(pay, headers=owner))
    assert [(e["kind"], e["amount"], e["method"], e["voided_at"] is not None) for e in ledger] == [
        ("payment", "400.00", "bank_transfer", False), ("payment", "600.00", "wallet", False),
        ("refund", "250.00", "wallet", True)]

    from app.platform_core.shared_kernel.utils import utcnow
    month = utcnow().strftime("%Y-%m")
    [statement] = await ok(await http_env.client.get(f"{org}/commissions/statements?month={month}", headers=owner))
    assert statement["totals"] == {"EGP": "100.00"} and statement["sales"] == {"EGP": "1000.00"}
    assert [(line["amount"], line["commission_amount"], line["method"]) for line in statement["lines"]] == [
        ("400.00", "40.00", "bank_transfer"), ("600.00", "60.00", "wallet")]
    csv = await http_env.client.get(f"{org}/commissions/statements.csv?month={month}", headers=owner)
    assert "recorded_at,kind,method,amount" in csv.text and ",payment,wallet,600.00,EGP,60.00,EGP" in csv.text

    member = http_env.bearer((await http_env.client.post(f"{API}/auth/login", json={
        "org_slug": tenant.slug, "email": str(mate.email), "password": PASSWORD})).json())
    assert (await http_env.client.get(pay, headers=member)).status_code == 200  # members see orders
    other = await http_env.create_tenant("ledger-other")
    await _seed_and_owner(http_env, other)
    stranger = http_env.bearer(await http_env.login_ok(other))
    assert (await http_env.client.get(pay, headers=stranger)).status_code == 403
    assert (await http_env.client.post(pay, headers=stranger, json={"amount": "1", "method": "cash"})).status_code == 403
