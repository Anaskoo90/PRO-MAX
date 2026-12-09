"""
Egress transport for EXECUTE_WEBHOOK that binds the SSRF check to the socket.

The previous design validated a hostname's DNS answers and then handed the
URL to httpx, which resolved the name a second time when connecting. A DNS
server that answers "public" first and "internal" second (DNS rebinding)
therefore steered the connection to an internal address after validation
had passed.

``PinnedPublicNetworkBackend`` closes that gap inside httpcore's
``connect_tcp``, which is where the destination is actually chosen:

1. refuse any port outside ``ALLOWED_WEBHOOK_PORTS``;
2. resolve the hostname exactly once (an IP literal is not resolved);
3. refuse on a DNS error, a timeout, an empty answer, or if ANY answer is
   not a permitted public address (mixed answers are refused as a whole,
   never filtered, so an attacker cannot rely on address ordering);
4. open the TCP connection to a vetted IP literal - never to the name.

Connection set-up has ONE deadline: the caller's connect timeout, capped at
``MAX_CONNECT_DEADLINE_SECONDS`` (which also applies when none is given).
DNS resolution, every TCP attempt and the TLS handshake all draw on it, and
at most ``MAX_CONNECT_ATTEMPTS_PER_FAMILY`` vetted addresses per IP family
are tried.
Without this, a DNS server that returns many unresponsive public addresses
could hold a webhook - and the user request running it - for
(answers x timeout): the per-attempt timeout would be multiplied by an
attacker-chosen count.

TLS verification is untouched; only the handshake's time is bounded.
httpcore takes the TLS ``server_hostname`` (SNI and certificate hostname
verification) from the request URL, not from the address passed to
``connect_tcp``, so the certificate is still verified against the original
hostname while the socket goes to the pinned IP.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import typing
from collections.abc import Awaitable, Callable, Iterable
from ipaddress import ip_address

import httpcore
import httpx

from app.workflow_engine.domain.webhook_destination import (
    ALLOWED_WEBHOOK_PORTS,
    IpAddress,
    is_permitted_webhook_address,
)

AddressResolver = Callable[[str, int], Awaitable[Iterable[IpAddress]]]

# Hard ceiling for connection set-up (DNS + TCP + TLS handshake together),
# whatever connect timeout the caller passes, or when it passes none.
MAX_CONNECT_DEADLINE_SECONDS = 5.0

# Vetted addresses tried per IP family, in resolver order. Two covers a
# routine single-host failure; more would only give an attacker who controls
# DNS more attempts within the deadline.
MAX_CONNECT_ATTEMPTS_PER_FAMILY = 2


async def resolve_addresses(hostname: str, port: int) -> list[IpAddress]:
    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(
        hostname, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    addresses: list[IpAddress] = []
    for record in records:
        address = ip_address(str(record[4][0]).split("%", maxsplit=1)[0])
        if address not in addresses:
            addresses.append(address)
    return addresses


class WebhookDestinationRefusedError(httpcore.ConnectError):
    """Raised from ``connect_tcp`` before any connection attempt. httpx maps
    it to ``httpx.ConnectError`` with this exception as ``__cause__``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PinnedPublicNetworkBackend(httpcore.AsyncNetworkBackend):
    def __init__(
        self,
        *,
        resolver: AddressResolver = resolve_addresses,
        allowed_ports: Iterable[int] = ALLOWED_WEBHOOK_PORTS,
        is_permitted: Callable[[IpAddress], bool] = is_permitted_webhook_address,
        inner: httpcore.AsyncNetworkBackend | None = None,
        max_connect_deadline: float = MAX_CONNECT_DEADLINE_SECONDS,
        max_attempts_per_family: int = MAX_CONNECT_ATTEMPTS_PER_FAMILY,
    ) -> None:
        if max_connect_deadline <= 0 or max_attempts_per_family < 1:
            raise ValueError("connect deadline and attempt cap must be positive")
        self._resolver = resolver
        self._allowed_ports = frozenset(allowed_ports)
        self._is_permitted = is_permitted
        self._inner = inner if inner is not None else httpcore.AnyIOBackend()
        self._max_connect_deadline = max_connect_deadline
        self._max_attempts_per_family = max_attempts_per_family

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if port not in self._allowed_ports:
            raise WebhookDestinationRefusedError("port_not_allowed")
        loop = asyncio.get_running_loop()
        budget = (
            self._max_connect_deadline
            if timeout is None
            else min(timeout, self._max_connect_deadline)
        )
        deadline = loop.time() + budget
        # Every answer is vetted before any attempt (mixed answers are refused
        # as a whole); only then is the attempt list capped.
        addresses = await self._vetted_addresses(host, port, deadline)
        last_error: Exception | None = None
        for address in _capped_per_family(addresses, self._max_attempts_per_family):
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                stream = await asyncio.wait_for(
                    self._inner.connect_tcp(
                        str(address),
                        port,
                        timeout=remaining,
                        local_address=local_address,
                        socket_options=socket_options,
                    ),
                    remaining,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
                continue
            except TimeoutError as exc:
                last_error = httpcore.ConnectTimeout("connection deadline exceeded")
                last_error.__cause__ = exc
                continue
            return _DeadlineBoundStream(stream, deadline)
        if last_error is None:
            raise httpcore.ConnectTimeout("connection deadline exceeded")
        raise last_error

    async def _vetted_addresses(self, host: str, port: int, deadline: float) -> list[IpAddress]:
        try:
            literal: IpAddress | None = ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            addresses = [literal]
        else:
            try:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                addresses = list(await asyncio.wait_for(self._resolver(host, port), remaining))
            except (TimeoutError, OSError, ValueError, UnicodeError) as exc:
                raise WebhookDestinationRefusedError("destination_unresolvable") from exc
        if not addresses:
            raise WebhookDestinationRefusedError("destination_unresolvable")
        if not all(self._is_permitted(address) for address in addresses):
            raise WebhookDestinationRefusedError("destination_not_permitted")
        return addresses

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise WebhookDestinationRefusedError("unix_socket_not_allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _capped_per_family(addresses: list[IpAddress], cap: int) -> list[IpAddress]:
    """Resolver order kept; at most ``cap`` addresses of each IP version."""
    taken: dict[int, int] = {}
    capped: list[IpAddress] = []
    for address in addresses:
        if taken.get(address.version, 0) < cap:
            taken[address.version] = taken.get(address.version, 0) + 1
            capped.append(address)
    return capped


class _DeadlineBoundStream(httpcore.AsyncNetworkStream):
    """The connected TCP stream, with its TLS handshake held to what is left
    of the connection deadline (httpcore would otherwise give the handshake
    a fresh, full connect timeout)."""

    def __init__(self, stream: httpcore.AsyncNetworkStream, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._stream.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._stream.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._stream.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        remaining = self._deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            await self._stream.aclose()
            raise httpcore.ConnectTimeout("connection deadline exceeded")
        bounded = remaining if timeout is None else min(timeout, remaining)
        try:
            return await asyncio.wait_for(
                self._stream.start_tls(
                    ssl_context, server_hostname=server_hostname, timeout=bounded
                ),
                bounded,
            )
        except TimeoutError as exc:
            await self._stream.aclose()
            raise httpcore.ConnectTimeout("connection deadline exceeded") from exc

    def get_extra_info(self, info: str) -> typing.Any:
        return self._stream.get_extra_info(info)


class PinnedPublicTransport(httpx.AsyncHTTPTransport):
    """``httpx.AsyncHTTPTransport`` whose connection pool uses
    ``PinnedPublicNetworkBackend``. No proxy, environment ignored, retries
    off, TLS verification on (``verify`` may only narrow trust, e.g. a test
    CA - callers never pass ``False``).

    httpx 0.28 exposes no public hook for a custom network backend, so the
    pool is rebuilt here from the one httpx created. If httpx internals ever
    change shape, construction fails instead of silently sending webhooks
    through an unpinned pool."""

    def __init__(
        self, *, backend: PinnedPublicNetworkBackend, verify: ssl.SSLContext | bool = True
    ) -> None:
        if verify is False:
            raise ValueError("TLS verification cannot be disabled for webhooks")
        super().__init__(verify=verify, trust_env=False, retries=0, http1=True, http2=False)
        pool = self._pool
        if type(pool) is not httpcore.AsyncConnectionPool:
            raise RuntimeError(
                "Unsupported httpx transport internals; refusing to send webhooks unpinned"
            )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=pool._ssl_context,
            max_connections=pool._max_connections,
            max_keepalive_connections=pool._max_keepalive_connections,
            keepalive_expiry=pool._keepalive_expiry,
            http1=True,
            http2=False,
            retries=0,
            network_backend=backend,
        )

    @property
    def network_backend(self) -> httpcore.AsyncNetworkBackend:
        return self._pool._network_backend
