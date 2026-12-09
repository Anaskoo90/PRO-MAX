"""Connect-time SSRF enforcement (infrastructure/webhook_egress.py).

The inner backend here records every connect attempt and never opens a real
socket, so "refused before any connection" is asserted directly."""

from __future__ import annotations

import asyncio
import socket
import ssl
from ipaddress import ip_address

import httpcore
import httpx
import pytest
from app.workflow_engine.infrastructure.webhook_egress import (
    MAX_CONNECT_ATTEMPTS_PER_FAMILY,
    MAX_CONNECT_DEADLINE_SECONDS,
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


# --- one connection deadline, attempts capped per IP family (review finding M1) ---
#
# Before this fix the connect timeout applied to EACH vetted address, with no
# overall deadline and no cap: a DNS server returning N unresponsive public
# addresses held a webhook (and the user request running it) for N x timeout.

TEN_V4 = [f"93.184.216.{i}" for i in range(10, 20)]
TEN_V6 = [f"2606:4700::{i:x}" for i in range(10, 20)]


class BlackholeBackend(httpcore.AsyncNetworkBackend):
    """Every connect hangs like a filtered route and IGNORES the timeout it is
    given, so only the backend's own deadline can end an attempt."""

    def __init__(self) -> None:
        self.attempts: list[tuple[str, float | None]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.attempts.append((host, timeout))
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class SlowFailingBackend(httpcore.AsyncNetworkBackend):
    """Each connect takes ``delay`` seconds and then fails."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.attempts: list[tuple[str, float | None]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.attempts.append((host, timeout))
        await asyncio.sleep(self.delay)
        raise httpcore.ConnectError("refused")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def _elapsed_since(started: float) -> float:
    return asyncio.get_running_loop().time() - started


async def test_many_unresponsive_answers_cannot_multiply_the_connect_timeout() -> None:
    inner = BlackholeBackend()
    backend = PinnedPublicNetworkBackend(resolver=answers(TEN_V4 + TEN_V6), inner=inner)
    started = asyncio.get_running_loop().time()

    with pytest.raises(httpcore.ConnectTimeout):
        await backend.connect_tcp("many.attacker.example", 443, timeout=0.4)

    assert _elapsed_since(started) < 0.4 + 0.2  # one budget, not 20 x 0.4 s = 8 s
    assert len(inner.attempts) == 1  # the first blackholed attempt used the whole budget


async def test_attempts_are_capped_at_two_per_family_in_resolver_order() -> None:
    inner = RecordingBackend()  # fails immediately
    ordered = [
        "2606:4700::1",
        "93.184.216.34",
        "2606:4700::2",
        "2606:4700::3",
        "93.184.216.35",
        "93.184.216.36",
    ]
    backend = PinnedPublicNetworkBackend(resolver=answers(ordered), inner=inner)

    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("many.example", 443, timeout=1.0)

    assert [host for host, _ in inner.connected] == [
        "2606:4700::1",
        "93.184.216.34",
        "2606:4700::2",
        "93.184.216.35",
    ]


async def test_each_attempt_gets_only_the_remaining_budget() -> None:
    inner = SlowFailingBackend(delay=0.15)
    backend = PinnedPublicNetworkBackend(resolver=answers(TEN_V4[:2] + TEN_V6[:2]), inner=inner)
    started = asyncio.get_running_loop().time()

    with pytest.raises((httpcore.ConnectError, httpcore.ConnectTimeout)):
        await backend.connect_tcp("slow.example", 443, timeout=0.4)

    assert _elapsed_since(started) < 0.4 + 0.2
    given = [timeout for _, timeout in inner.attempts]
    assert len(given) == 3  # 0.15 + 0.15 + (cut at 0.4); the 4th never starts
    assert given[0] <= 0.4 and given[1] < given[0] and given[2] < given[1]


async def test_slow_dns_draws_on_the_same_deadline() -> None:
    async def slow_resolver(host: str, port: int):
        await asyncio.sleep(0.3)
        return [ip_address("93.184.216.34")]

    inner = BlackholeBackend()
    backend = PinnedPublicNetworkBackend(resolver=slow_resolver, inner=inner)
    started = asyncio.get_running_loop().time()

    with pytest.raises(httpcore.ConnectTimeout):
        await backend.connect_tcp("slow-dns.example", 443, timeout=0.4)

    assert _elapsed_since(started) < 0.4 + 0.2
    assert inner.attempts and inner.attempts[0][1] <= 0.11  # only what DNS left over


async def test_dns_slower_than_the_deadline_is_refused_without_connecting() -> None:
    async def hanging_resolver(host: str, port: int):
        await asyncio.sleep(3600)
        return [ip_address("93.184.216.34")]

    inner = BlackholeBackend()
    backend = PinnedPublicNetworkBackend(resolver=hanging_resolver, inner=inner)
    started = asyncio.get_running_loop().time()

    with pytest.raises(WebhookDestinationRefusedError) as exc_info:
        await backend.connect_tcp("hanging-dns.example", 443, timeout=0.3)

    assert exc_info.value.reason == "destination_unresolvable"
    assert _elapsed_since(started) < 0.3 + 0.2
    assert inner.attempts == []


async def test_tls_handshake_gets_only_the_remaining_budget() -> None:
    handshake_timeouts: list[float | None] = []

    class SilentTlsStream(httpcore.AsyncNetworkStream):
        async def read(self, max_bytes, timeout=None):
            return b""

        async def write(self, buffer, timeout=None):
            return None

        async def aclose(self):
            return None

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            handshake_timeouts.append(timeout)
            await asyncio.sleep(3600)  # server never completes the handshake

        def get_extra_info(self, info):
            return None

    class SlowRouteBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self, host, port, timeout=None, local_address=None, socket_options=None
        ):
            await asyncio.sleep(0.25)
            return SilentTlsStream()

        async def sleep(self, seconds):
            await asyncio.sleep(seconds)

    backend = PinnedPublicNetworkBackend(
        resolver=answers(["93.184.216.34"]), inner=SlowRouteBackend()
    )
    started = asyncio.get_running_loop().time()
    stream = await backend.connect_tcp("slow-tls.example", 443, timeout=0.4)

    with pytest.raises(httpcore.ConnectTimeout):
        # httpcore passes the full connect timeout again for the handshake
        await stream.start_tls(
            ssl.create_default_context(), server_hostname="slow-tls.example", timeout=0.4
        )

    assert _elapsed_since(started) < 0.4 + 0.2  # TCP + TLS share one budget, not 0.25 + 0.4
    assert handshake_timeouts[0] is not None and handshake_timeouts[0] <= 0.16


@pytest.mark.parametrize("caller_timeout", [None, 60.0])
async def test_the_backend_ceiling_applies_without_or_above_a_caller_timeout(
    caller_timeout,
) -> None:
    inner = BlackholeBackend()
    backend = PinnedPublicNetworkBackend(
        resolver=answers(TEN_V4), inner=inner, max_connect_deadline=0.3
    )
    started = asyncio.get_running_loop().time()

    with pytest.raises(httpcore.ConnectTimeout):
        await backend.connect_tcp("ceiling.example", 443, timeout=caller_timeout)

    assert _elapsed_since(started) < 0.3 + 0.2


async def test_every_answer_is_vetted_even_beyond_the_attempt_cap() -> None:
    """The cap limits attempts, never vetting: a private 5th answer still
    refuses the whole name before anything is attempted."""
    inner = RecordingBackend()
    mixed = ["93.184.216.34", "93.184.216.35", "93.184.216.36", "2606:4700::1", "127.0.0.1"]
    backend = PinnedPublicNetworkBackend(resolver=answers(mixed), inner=inner)

    with pytest.raises(WebhookDestinationRefusedError) as exc_info:
        await backend.connect_tcp("mixed.example", 443, timeout=1.0)

    assert exc_info.value.reason == "destination_not_permitted"
    assert inner.connected == []


@pytest.mark.parametrize(
    "kwargs",
    [{"max_connect_deadline": 0}, {"max_connect_deadline": -1}, {"max_attempts_per_family": 0}],
)
async def test_backend_refuses_non_positive_limits(kwargs) -> None:
    with pytest.raises(ValueError):
        PinnedPublicNetworkBackend(inner=RecordingBackend(), **kwargs)


async def test_defaults_are_five_seconds_and_two_attempts_per_family() -> None:
    assert MAX_CONNECT_DEADLINE_SECONDS == 5.0
    assert MAX_CONNECT_ATTEMPTS_PER_FAMILY == 2
