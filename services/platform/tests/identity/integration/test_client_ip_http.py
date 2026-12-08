# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.
"""P0-3 through the real application: spoofed X-Forwarded-For is ignored unless the
TCP peer is a configured trusted proxy, and behind a trusted proxy each real client
gets its own address (sessions, brute-force guard)."""

from __future__ import annotations

import random

import httpx
import pytest
from app.main import app
from app.platform_core.api import client_ip as client_ip_module

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _random_public_ip() -> str:
    return f"198.51.{random.randint(0, 255)}.{random.randint(1, 254)}"


async def _login(
    client: httpx.AsyncClient, tenant, *, forwarded_for: str | None, password=PASSWORD
):
    headers = {"X-Forwarded-For": forwarded_for} if forwarded_for else {}
    return await client.post(
        f"{API}/auth/login",
        json={"org_slug": tenant.slug, "email": tenant.email, "password": password},
        headers=headers,
    )


async def _session_ips(client: httpx.AsyncClient, tokens: dict) -> list[str]:
    response = await client.get(
        f"{API}/auth/sessions", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert response.status_code == 200, response.text
    return [s["ip_address"] for s in response.json()["data"]]


@pytest.fixture
def trust_proxies(monkeypatch):
    def _set(*cidrs: str) -> None:
        parsed = client_ip_module.parse_trusted_proxies(cidrs)
        monkeypatch.setattr(client_ip_module, "_configured_trusted_proxies", lambda: parsed)

    return _set


async def test_untrusted_peer_cannot_spoof_its_ip(http_env, trust_proxies) -> None:
    trust_proxies()  # production default: no trusted proxy
    tenant = await http_env.create_tenant("xff-spoof")
    response = await _login(http_env.client, tenant, forwarded_for="1.2.3.4")
    assert response.status_code == 200, response.text

    ips = await _session_ips(http_env.client, response.json())
    assert ips and "1.2.3.4" not in ips


async def test_a_trusted_proxy_forwards_the_real_client_ip(http_env, trust_proxies) -> None:
    proxy_ip = f"10.{random.randint(1, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
    trust_proxies(f"{proxy_ip}/32")
    tenant = await http_env.create_tenant("xff-trusted")
    real_client = _random_public_ip()
    transport = httpx.ASGITransport(app=app, client=(proxy_ip, 5555))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as via_proxy:
        response = await _login(via_proxy, tenant, forwarded_for=f"6.6.6.6, {real_client}")
        assert response.status_code == 200, response.text
        assert await _session_ips(via_proxy, response.json()) == [real_client]


async def test_behind_a_trusted_proxy_one_attacker_cannot_lock_out_other_clients(
    http_env, trust_proxies
) -> None:
    proxy_ip = f"10.{random.randint(1, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
    trust_proxies(f"{proxy_ip}/32")
    target = await http_env.create_tenant("xff-bruteforce-target")
    bystander = await http_env.create_tenant("xff-bruteforce-bystander")
    attacker, victim = _random_public_ip(), _random_public_ip()
    while victim == attacker:
        victim = _random_public_ip()
    transport = httpx.ASGITransport(app=app, client=(proxy_ip, 5555))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as via_proxy:
        for _ in range(21):
            await _login(via_proxy, target, forwarded_for=attacker, password="wrong")

        # The attacker's own address is throttled, even with correct credentials...
        throttled = await _login(via_proxy, bystander, forwarded_for=attacker)
        assert throttled.status_code != 200
        assert "Too many attempts" in throttled.text

        # ...but nobody else behind the same proxy is.
        ok = await _login(via_proxy, bystander, forwarded_for=victim)
        assert ok.status_code == 200, ok.text


async def test_a_neighbour_of_the_proxy_cannot_spoof(http_env, trust_proxies) -> None:
    """Only the listed proxy address is trusted, not other hosts on its network (review C4)."""
    proxy_ip = "10.77.0.10"
    trust_proxies(f"{proxy_ip}/32")
    tenant = await http_env.create_tenant("xff-neighbour")
    transport = httpx.ASGITransport(app=app, client=("10.77.0.11", 5555))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as neighbour:
        response = await _login(neighbour, tenant, forwarded_for="1.2.3.4")
        assert response.status_code == 200, response.text
        assert await _session_ips(neighbour, response.json()) == ["10.77.0.11"]


@pytest.mark.parametrize(
    ("proxy_ip", "forwarded_for", "expected"),
    [
        ("2001:db8:ffff::10", "2001:db8:1::{n}", "2001:db8:1::{n}"),
        ("10.78.0.10", "[2001:db8:2::{n}]:443", "2001:db8:2::{n}"),
        ("10.79.0.10", "198.51.100.{n}:50123", "198.51.100.{n}"),
    ],
)
async def test_ipv6_and_port_forms_reach_the_session_record(
    http_env, trust_proxies, proxy_ip, forwarded_for, expected
) -> None:
    n = random.randint(1, 250)
    trust_proxies(proxy_ip)
    tenant = await http_env.create_tenant("xff-forms")
    transport = httpx.ASGITransport(app=app, client=(proxy_ip, 5555))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as via_proxy:
        response = await _login(via_proxy, tenant, forwarded_for=forwarded_for.format(n=n))
        assert response.status_code == 200, response.text
        assert await _session_ips(via_proxy, response.json()) == [expected.format(n=n)]
