"""HttpxWebhookExecutor end to end through the real pinned transport.

Earlier versions of these tests injected ``httpx.MockTransport``, which
replaces the whole connection layer - so they could not see that httpx
resolved the hostname a second time at connect time (the DNS-rebinding
gap). These tests keep httpx's real transport and connection pool and swap
only the lowest layer: a scripted network backend that records which IP the
socket would open, the TLS server name, and the bytes written."""

from __future__ import annotations

import asyncio
import json
from ipaddress import ip_address

import httpcore
import pytest
from app.workflow_engine.domain.exceptions import WebhookExecutionFailedError
from app.workflow_engine.infrastructure.webhook_egress import PinnedPublicNetworkBackend
from app.workflow_engine.infrastructure.webhook_executor import HttpxWebhookExecutor

pytestmark = pytest.mark.asyncio


class ScriptedStream(httpcore.AsyncNetworkStream):
    def __init__(self, backend: ScriptedBackend) -> None:
        self._backend = backend
        self._reads = list(backend.responses)

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._reads.pop(0) if self._reads else b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._backend.written += buffer

    async def aclose(self) -> None:
        return None

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self._backend.tls_server_names.append(server_hostname)
        return self

    def get_extra_info(self, info: str):
        return None


class ScriptedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, *responses: bytes) -> None:
        self.responses = responses or (b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n",)
        self.connected: list[tuple[str, int]] = []
        self.tls_server_names: list[str | None] = []
        self.written = b""

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connected.append((host, port))
        return ScriptedStream(self)

    async def sleep(self, seconds: float) -> None:
        return None


def resolver_returning(*sequence: list[str]):
    calls: list[str] = []

    async def resolve(host: str, port: int):
        calls.append(host)
        return [ip_address(a) for a in sequence[min(len(calls), len(sequence)) - 1]]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


def executor_with(scripted: ScriptedBackend, resolver) -> HttpxWebhookExecutor:
    return HttpxWebhookExecutor(
        network_backend=PinnedPublicNetworkBackend(resolver=resolver, inner=scripted)
    )


async def test_public_https_webhook_is_posted_to_the_vetted_ip_with_the_original_tls_name() -> None:
    scripted = ScriptedBackend()
    resolver = resolver_returning(["93.184.216.34"])

    await executor_with(scripted, resolver).execute(
        url="https://hooks.example.com/events", payload={"event": "task.completed"}
    )

    assert resolver.calls == ["hooks.example.com"]
    assert scripted.connected == [("93.184.216.34", 443)]
    assert scripted.tls_server_names == ["hooks.example.com"]  # SNI + cert check use the hostname
    head, _, body = scripted.written.partition(b"\r\n\r\n")
    assert head.startswith(b"POST /events HTTP/1.1") and b"\r\nHost: hooks.example.com" in head
    assert json.loads(body) == {"event": "task.completed"}


async def test_dns_rebinding_cannot_redirect_the_connection() -> None:
    """Regression for P0-1: first answer public, every later answer internal."""
    scripted = ScriptedBackend()
    resolver = resolver_returning(["93.184.216.34"], ["127.0.0.1"])

    await executor_with(scripted, resolver).execute(
        url="https://rebind.attacker.example/hook", payload={}
    )

    assert len(resolver.calls) == 1
    assert scripted.connected == [("93.184.216.34", 443)]


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/events",
        "https://localhost/events",
        "https://service.internal/events",
        "https://user:password@hooks.example.com/events",
        "https://hooks.example.com:8443/events",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/admin",
        "https://[64:ff9b::a9fe:a9fe]/latest/meta-data",
        "https://2130706433/admin",
        "https://%31%32%37.0.0.1/admin",
        "https://127.0.0.1./admin",
        "https://xn--localhost-.example/",  # malformed IDNA label: httpx raises IDNAError
        "https://\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54/",
        "not-a-url",
    ],
)
async def test_undeliverable_urls_are_refused_before_dns_or_connect(url: str) -> None:
    scripted = ScriptedBackend()
    resolver = resolver_returning(["93.184.216.34"])

    with pytest.raises(WebhookExecutionFailedError, match="not permitted|invalid"):
        await executor_with(scripted, resolver).execute(url=url, payload={})

    assert resolver.calls == [] and scripted.connected == []


@pytest.mark.parametrize(
    "answers", [["10.0.0.8"], ["93.184.216.34", "192.168.1.5"], ["::ffff:127.0.0.1"]]
)
async def test_hostnames_resolving_to_non_public_addresses_are_refused(answers: list[str]) -> None:
    scripted = ScriptedBackend()

    with pytest.raises(WebhookExecutionFailedError, match="not permitted"):
        await executor_with(scripted, resolver_returning(answers)).execute(
            url="https://hooks.example.com/events", payload={}
        )

    assert scripted.connected == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirects_are_not_followed(status: int) -> None:
    scripted = ScriptedBackend(
        f"HTTP/1.1 {status} Moved\r\n"
        "Location: https://127.0.0.1/admin\r\n"
        "Content-Length: 0\r\n\r\n".encode()
    )

    with pytest.raises(WebhookExecutionFailedError, match="request failed"):
        await executor_with(scripted, resolver_returning(["93.184.216.34"])).execute(
            url="https://hooks.example.com/events", payload={}
        )

    assert scripted.connected == [("93.184.216.34", 443)]  # one request, no second hop


async def test_server_errors_fail_the_action() -> None:
    scripted = ScriptedBackend(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n")

    with pytest.raises(WebhookExecutionFailedError, match="request failed"):
        await executor_with(scripted, resolver_returning(["93.184.216.34"])).execute(
            url="https://hooks.example.com/events", payload={}
        )


async def test_dns_failures_are_refused_without_exposing_the_url() -> None:
    async def failing_resolver(hostname: str, port: int):
        raise OSError("dns unavailable")

    scripted = ScriptedBackend()
    with pytest.raises(WebhookExecutionFailedError, match="not permitted") as exc_info:
        await executor_with(scripted, failing_resolver).execute(
            url="https://hooks.example.com/events?secret=do-not-expose", payload={}
        )

    assert "do-not-expose" not in str(exc_info.value)
    assert "hooks.example.com" not in str(exc_info.value)
    assert scripted.connected == []


async def test_default_executor_uses_short_connect_timeout_and_pinned_backend() -> None:
    executor = HttpxWebhookExecutor()
    assert executor._timeout.connect == 5.0
    assert isinstance(executor._network_backend, PinnedPublicNetworkBackend)


class _Blackhole(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.attempts = 0

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.attempts += 1
        await asyncio.sleep(3600)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


async def test_attacker_dns_with_many_dead_addresses_cannot_stall_the_executor() -> None:
    """Regression for review finding M1, through the public executor API:
    20 unresponsive public answers cost one connect budget, not 20."""
    dead = [f"93.184.216.{i}" for i in range(10, 20)] + [f"2606:4700::{i:x}" for i in range(10, 20)]
    inner = _Blackhole()
    executor = HttpxWebhookExecutor(
        connect_timeout_seconds=0.3,
        network_backend=PinnedPublicNetworkBackend(resolver=resolver_returning(dead), inner=inner),
    )
    started = asyncio.get_running_loop().time()

    with pytest.raises(WebhookExecutionFailedError, match="request failed"):
        await executor.execute(url="https://many.attacker.example/hook", payload={})

    assert asyncio.get_running_loop().time() - started < 0.3 + 0.25
    assert inner.attempts == 1
