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
prepending fake entries cannot change the result. A malformed entry stops the
walk and the nearest trusted hop is used instead of guessing. ``Forwarded``
and ``X-Real-IP`` are deliberately not read: one header, one rule.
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
    """Parse CIDRs (or bare addresses). Raises ValueError on anything invalid."""
    return tuple(ipaddress.ip_network(cidr.strip(), strict=False) for cidr in cidrs)


def _parse_ip(value: str) -> IpAddress | None:
    candidate = value.strip()
    if not candidate:
        return None
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return None
    # Normalise IPv4-mapped IPv6 (::ffff:10.0.0.1) so it matches IPv4 networks.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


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
    peer = _parse_ip(peer_host)
    if peer is None or not trusted_proxies or not _is_trusted(peer, trusted_proxies):
        return peer_host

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
