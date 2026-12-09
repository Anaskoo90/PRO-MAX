"""Connect-time SSRF enforcement (infrastructure/webhook_egress.py).

The inner backend here records every connect attempt and never opens a real
socket, so "refused before any connection" is asserted directly."""

from __future__ import annotations

import asyncio
import socket
from ipaddress import ip_address

import httpcore
import httpx
import pytest
from app.workflow_engine.infrastructure.webhook_egress import (
    PinnedPublicNetworkBackend,
    PinnedPublicTransport,
    WebhookDestinationRefusedError,
)

pytestmark = pytest.mark.asyncio


class RecordingBackend(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.connected: list[tuple[str, int]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connected.append((host, port))
        raise httpcore.ConnectError("recorded, not connected")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise AssertionError("must never be reached")

    async def sleep(self, seconds: float) -> None:
        return None


def answers(*sequence: list[str]):
    """A resolver that returns the next answer list on each call (the last one
    repeats) and counts its calls - the shape of a rebinding DNS server."""
    calls: list[str] = []

    async def resolve(host: str, port: int):
        calls.append(host)
        return [ip_address(a) for a in sequence[min(len(calls), len(sequence)) - 1]]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


async def test_rebinding_resolves_once_and_connects_only_to_the_vetted_address() -> None:
    resolver = answers(["93.184.216.34"], ["127.0.0.1"], ["127.0.0.1"])
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(resolver=resolver, inner=inner)

    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("rebind.attacker.example", 443)

    assert resolver.calls == ["rebind.attacker.example"]
    assert inner.connected == [("93.184.216.34", 443)]


async def test_every_vetted_answer_is_tried_and_nothing_else() -> None:
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(
        resolver=answers(["93.184.216.34", "2606:4700:4700::1111"]), inner=inner
    )

    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("hooks.example.com", 443)

    assert inner.connected == [("93.184.216.34", 443), ("2606:4700:4700::1111", 443)]


@pytest.mark.parametrize(
    "mixed",
    [
        ["93.184.216.34", "127.0.0.1"],
        ["10.0.0.1", "8.8.8.8"],
        ["2606:4700:4700::1111", "::ffff:10.0.0.1"],
        ["8.8.8.8", "64:ff9b::a9fe:a9fe"],
        ["8.8.8.8", "fd00::1"],
    ],
)
async def test_mixed_public_and_private_answers_are_refused_without_connecting(
    mixed: list[str],
) -> None:
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(resolver=answers(mixed), inner=inner)

    with pytest.raises(WebhookDestinationRefusedError) as exc_info:
        await backend.connect_tcp("mixed.example", 443)

    assert exc_info.value.reason == "destination_not_permitted"
    assert inner.connected == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "::127.0.0.1",
        "224.0.0.1",
    ],
)
async def test_private_only_answers_are_refused(address: str) -> None:
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(resolver=answers([address]), inner=inner)

    with pytest.raises(WebhookDestinationRefusedError):
        await backend.connect_tcp("internal.example", 443)
    assert inner.connected == []


async def test_dns_errors_empty_answers_and_timeouts_fail_closed() -> None:
    async def gai_error(host, port):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    async def value_error(host, port):
        raise ValueError("garbage in answer")

    async def unicode_error(host, port):
        raise UnicodeError("label too long")

    async def hangs(host, port):
        await asyncio.sleep(10)
        return [ip_address("8.8.8.8")]

    for resolver, timeout in (
        (gai_error, 1.0),
        (value_error, 1.0),
        (unicode_error, 1.0),
        (answers([]), 1.0),
        (hangs, 0.05),
    ):
        inner = RecordingBackend()
        backend = PinnedPublicNetworkBackend(resolver=resolver, inner=inner)
        with pytest.raises(WebhookDestinationRefusedError) as exc_info:
            await backend.connect_tcp("hooks.example.com", 443, timeout=timeout)
        assert exc_info.value.reason == "destination_unresolvable"
        assert inner.connected == []


@pytest.mark.parametrize("port", [22, 80, 3306, 5432, 6379, 8080, 8443, 9200, 11211, 0, 65535])
async def test_ports_other_than_443_are_refused_before_dns(port: int) -> None:
    resolver = answers(["8.8.8.8"])
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(resolver=resolver, inner=inner)

    with pytest.raises(WebhookDestinationRefusedError) as exc_info:
        await backend.connect_tcp("hooks.example.com", port)

    assert exc_info.value.reason == "port_not_allowed"
    assert resolver.calls == [] and inner.connected == []


@pytest.mark.parametrize(
    "literal", ["127.0.0.1", "::1", "::ffff:127.0.0.1", "169.254.169.254", "64:ff9b::a9fe:a9fe"]
)
async def test_ip_literals_are_vetted_without_dns(literal: str) -> None:
    resolver = answers(["8.8.8.8"])
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(resolver=resolver, inner=inner)

    with pytest.raises(WebhookDestinationRefusedError):
        await backend.connect_tcp(literal, 443)
    assert resolver.calls == [] and inner.connected == []


async def test_public_ip_literal_connects_without_dns() -> None:
    resolver = answers(["127.0.0.1"])
    inner = RecordingBackend()
    backend = PinnedPublicNetworkBackend(resolver=resolver, inner=inner)

    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("8.8.8.8", 443)
    assert resolver.calls == [] and inner.connected == [("8.8.8.8", 443)]


async def test_unix_sockets_are_refused() -> None:
    with pytest.raises(WebhookDestinationRefusedError):
        await PinnedPublicNetworkBackend(inner=RecordingBackend()).connect_unix_socket(
            "/var/run/docker.sock"
        )


async def test_transport_pool_uses_the_pinned_backend() -> None:
    """Guard against an httpx upgrade silently replacing the pool."""
    backend = PinnedPublicNetworkBackend(inner=RecordingBackend())
    transport = PinnedPublicTransport(backend=backend)
    assert type(transport._pool) is httpcore.AsyncConnectionPool
    assert transport.network_backend is backend


async def test_transport_refuses_to_disable_tls_verification() -> None:
    with pytest.raises(ValueError):
        PinnedPublicTransport(
            backend=PinnedPublicNetworkBackend(inner=RecordingBackend()), verify=False
        )


async def test_transport_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
    ):
        monkeypatch.setenv(name, "http://127.0.0.1:3128")
    inner = RecordingBackend()
    transport = PinnedPublicTransport(
        backend=PinnedPublicNetworkBackend(resolver=answers(["93.184.216.34"]), inner=inner)
    )

    async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
        with pytest.raises(httpx.ConnectError):
            await client.post("https://hooks.example.com/events", json={})

    assert inner.connected == [("93.184.216.34", 443)]  # direct to the vetted IP, never the proxy
