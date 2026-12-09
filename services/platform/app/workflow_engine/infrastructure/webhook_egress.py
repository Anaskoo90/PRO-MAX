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

TLS is untouched. httpcore takes the TLS ``server_hostname`` (SNI and
certificate hostname verification) from the request URL, not from the
address passed to ``connect_tcp``, so the certificate is still verified
against the original hostname while the socket goes to the pinned IP.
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
    ) -> None:
        self._resolver = resolver
        self._allowed_ports = frozenset(allowed_ports)
        self._is_permitted = is_permitted
        self._inner = inner if inner is not None else httpcore.AnyIOBackend()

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
        addresses = await self._vetted_addresses(host, port, timeout)
        last_error: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        assert last_error is not None  # addresses is never empty here
        raise last_error

    async def _vetted_addresses(
        self, host: str, port: int, timeout: float | None
    ) -> list[IpAddress]:
        try:
            literal: IpAddress | None = ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            addresses = [literal]
        else:
            try:
                addresses = list(await asyncio.wait_for(self._resolver(host, port), timeout))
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
