"""Client IP resolution behind reverse proxies (P0-3).

Why this exists
---------------
The client IP feeds security decisions: the per-IP login brute-force guard, the
organization IP allow/deny lists, suspicious-login detection and audit records.
The routes used to read ``request.client.host`` directly while uvicorn runs with
``--no-proxy-headers``. That is spoof-proof, but behind a reverse proxy or load
balancer every request appears to come from the proxy, so one attacker can trip
the brute-force guard for every user, IP allow-lists match the proxy instead of
the user, and audit records carry the proxy address. Trusting
``X-Forwarded-For`` unconditionally would be worse: any client could pick its own
IP and walk straight through the allow-list and the brute-force guard.

Policy
------
``X-Forwarded-For`` is honoured only when the TCP peer is inside
``trusted_proxy_cidrs`` (empty by default, meaning: no proxy is trusted and the
peer address is used as is). The header is then read right to left, skipping
addresses that are themselves trusted proxies; the first untrusted address is
the client. Anything left of it was written by the client and is ignored, so
prepending fake entries cannot change the result. Elements may carry a port
(``1.2.3.4:5678``, ``[2001:db8::1]:443``). A malformed entry stops the walk and
the nearest trusted hop is used instead of guessing. ``Forwarded`` and
``X-Real-IP`` are deliberately not read: one header, one rule. Addresses are
always reported normalised (IPv4-mapped IPv6 as IPv4).

Configuration rule: ``trusted_proxy_cidrs`` must contain only the proxies'
own addresses. Any host inside a trusted network is skipped like a proxy, so
it can claim any client address - which is why settings refuse broad networks
(see PlatformSettings).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from functools import lru_cache

from fastapi import Request

from app.platform_core.configuration.settings import get_settings

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

UNKNOWN_CLIENT_IP = "unknown"


def parse_trusted_proxies(cidrs: Iterable[str]) -> tuple[IpNetwork, ...]:
    """Parse CIDRs (or bare addresses). Raises ValueError on anything invalid, including an
    IPv6 zone index, which membership checks would silently ignore."""
    networks = tuple(ipaddress.ip_network(cidr.strip(), strict=False) for cidr in cidrs)
    for network in networks:
        if isinstance(network, ipaddress.IPv6Network) and network.network_address.scope_id:
            raise ValueError(f"a trusted proxy cannot have an IPv6 zone index: {network}")
    return networks


def _normalise(address: IpAddress) -> IpAddress:
    # IPv4-mapped IPv6 (::ffff:10.0.0.1, what a dual-stack socket reports for an IPv4 peer)
    # is the IPv4 address: compare and report it as such, or IPv4 allow/deny lists miss it.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _parse_ip(value: str) -> IpAddress | None:
    """One X-Forwarded-For element: an address, optionally with a port as some proxies
    append it ("198.51.100.7:50123", "[2001:db8::7]:443", "[2001:db8::7]")."""
    candidate = value.strip()
    if not candidate:
        return None
    if candidate.startswith("["):
        host, bracket, rest = candidate[1:].partition("]")
        if not bracket or (rest and not (rest.startswith(":") and rest[1:].isdigit())):
            return None
        candidate = host
    elif candidate.count(":") == 1:  # IPv4 with a port (a bare IPv6 address has 2+ colons)
        host, _, port = candidate.partition(":")
        if not port.isdigit():
            return None
        candidate = host
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id:
        return None  # a zone index is meaningless off the proxy's own host
    return _normalise(address)


def _is_trusted(address: IpAddress, trusted: Sequence[IpNetwork]) -> bool:
    return any(address.version == net.version and address in net for net in trusted)


def resolve_client_ip(
    peer_host: str | None,
    forwarded_for: Sequence[str],
    trusted_proxies: Sequence[IpNetwork],
) -> str:
    """Return the client IP for a request.

    ``peer_host`` is the TCP peer (``request.client.host``); ``forwarded_for`` is
    every ``X-Forwarded-For`` header value in arrival order.
    """
    if peer_host is None:
        return UNKNOWN_CLIENT_IP
    try:
        peer = _normalise(ipaddress.ip_address(peer_host))
    except ValueError:
        return peer_host  # not an IP (e.g. a unix socket or test client name): unchanged
    if not trusted_proxies or not _is_trusted(peer, trusted_proxies):
        return str(peer)

    hops = [hop for value in forwarded_for for hop in value.split(",")]
    nearest_trusted: IpAddress = peer
    for raw_hop in reversed(hops):
        hop = _parse_ip(raw_hop)
        if hop is None:
            # Broken chain: do not guess past it.
            return str(nearest_trusted)
        if not _is_trusted(hop, trusted_proxies):
            return str(hop)
        nearest_trusted = hop
    # Every hop (or none at all) is a trusted proxy: the request originated there.
    return str(nearest_trusted)


@lru_cache
def _configured_trusted_proxies() -> tuple[IpNetwork, ...]:
    return parse_trusted_proxies(get_settings().trusted_proxy_cidrs)


def get_client_ip(request: Request) -> str:
    """FastAPI dependency: the client IP under the configured proxy-trust policy."""
    peer_host = request.client.host if request.client is not None else None
    return resolve_client_ip(
        peer_host,
        request.headers.getlist("x-forwarded-for"),
        _configured_trusted_proxies(),
    )
