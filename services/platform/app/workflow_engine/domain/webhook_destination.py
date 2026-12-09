"""
Destination policy for the EXECUTE_WEBHOOK action.

Pure policy (standard library only) shared by two enforcement points:

* save time - ``WorkflowAction.create`` rejects a webhook whose URL can never
  be delivered (wrong scheme, embedded credentials, a port outside the
  allowlist, an IP literal that is not a permitted destination). This is a
  fast, user-facing check; it does no DNS lookup, because a hostname's
  answers at save time prove nothing about its answers at send time.
* connect time - the egress transport in
  ``infrastructure/webhook_egress.py`` resolves the hostname exactly once,
  applies ``is_permitted_webhook_address`` to every answer, and connects only
  to a vetted IP literal. That is the authoritative check: it is bound to the
  address the socket actually uses, which closes the DNS-rebinding gap.
"""

from __future__ import annotations

import socket
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import urlsplit

IpAddress = IPv4Address | IPv6Address

# HTTPS on 443 only. Any other port needs a separately approved, documented
# allowlist change here - there is deliberately no runtime setting for it.
ALLOWED_WEBHOOK_PORTS: frozenset[int] = frozenset({443})

MAX_WEBHOOK_URL_LENGTH = 2048

_BLOCKED_HOSTNAME_SUFFIXES = (".localhost", ".local", ".internal")

# IPv6 is an allowlist: only global unicast (2000::/3) can be a destination.
# ``is_global`` alone is not enough - CPython reports, among others, NAT64
# (64:ff9b::/96), IPv4-compatible (::/96), IPv4-translated (::ffff:0:0/96),
# site-local (fec0::/10) and SRv6 (5f00::/16) as global, and a NAT64 or SIIT
# translator turns 64:ff9b::a9fe:a9fe or ::ffff:0:a9fe:a9fe into
# 169.254.169.254.
_IPV6_GLOBAL_UNICAST = ip_network("2000::/3")

# Inside 2000::/3, ranges that embed or translate to an IPv4 destination or
# are not routable on the public internet. Refused outright.
_REFUSED_IPV6_NETWORKS = tuple(
    ip_network(network)
    for network in (
        "2002::/16",  # 6to4 (embeds an IPv4 address)
        "2001::/32",  # Teredo (embeds an IPv4 address)
        "2001:20::/28",  # ORCHIDv2
        "2001:db8::/32",  # documentation
        "3fff::/20",  # documentation (RFC 9637)
    )
)


class WebhookDestinationRejected(ValueError):
    """The URL or address is not an allowed webhook destination.

    ``reason`` is a short, fixed code that never contains the URL, so it is
    safe to log and to store in events."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_permitted_webhook_address(address: IpAddress) -> bool:
    """True only for a publicly routable unicast address."""
    if isinstance(address, IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            address = mapped  # ::ffff:a.b.c.d is judged as a.b.c.d
        elif address not in _IPV6_GLOBAL_UNICAST or any(
            address in network for network in _REFUSED_IPV6_NETWORKS
        ):
            return False
    return address.is_global and not address.is_multicast


def is_blocked_webhook_hostname(hostname: str) -> bool:
    normalized = hostname.rstrip(".").lower()
    return normalized == "localhost" or normalized.endswith(_BLOCKED_HOSTNAME_SUFFIXES)


def validate_webhook_url(url: object) -> None:
    """Save-time check. Raises ``WebhookDestinationRejected`` with a fixed
    reason code; returns None when the URL may be stored."""
    if not isinstance(url, str) or not url:
        raise WebhookDestinationRejected("url_missing")
    if len(url) > MAX_WEBHOOK_URL_LENGTH:
        raise WebhookDestinationRejected("url_too_long")
    # Characters that different URL parsers disagree on are refused rather
    # than interpreted, so no parser differential can change the host.
    if any(ch.isspace() or ord(ch) < 0x20 or ch == "\x7f" or ch == "\\" for ch in url):
        raise WebhookDestinationRejected("url_invalid")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise WebhookDestinationRejected("url_invalid") from exc
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise WebhookDestinationRejected("scheme_not_https")
    if "@" in parts.netloc:
        raise WebhookDestinationRejected("credentials_not_allowed")
    # Percent-encoding in the authority (".%31", "%00", "%2f") means
    # different things to different parsers and resolvers; never accept it.
    if "%" in parts.netloc:
        raise WebhookDestinationRejected("url_invalid")
    if (port if port is not None else 443) not in ALLOWED_WEBHOOK_PORTS:
        raise WebhookDestinationRejected("port_not_allowed")
    hostname = _normalize_hostname(parts.hostname, bracketed="[" in parts.netloc)
    if is_blocked_webhook_hostname(hostname):
        raise WebhookDestinationRejected("destination_not_permitted")
    literal = _parse_ip_literal(hostname)
    if literal is None:
        return  # a DNS name: vetted at connect time, against the real answers
    if "%" in hostname or not is_permitted_webhook_address(literal):
        raise WebhookDestinationRejected("destination_not_permitted")


_HOSTNAME_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-_")


def _normalize_hostname(hostname: str, *, bracketed: bool) -> str:
    """Lower-case ASCII form without trailing dots, so the blocklist and the
    IP-literal check see what the resolver will see: Unicode names go through
    IDNA (which also folds compatibility forms such as fullwidth letters)."""
    if bracketed:
        return hostname  # an IPv6 literal; validated by _parse_ip_literal
    normalized = hostname.rstrip(".").lower()
    if not normalized.isascii():
        try:
            normalized = normalized.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise WebhookDestinationRejected("url_invalid") from exc
    if not normalized or not set(normalized) <= _HOSTNAME_CHARACTERS:
        raise WebhookDestinationRejected("url_invalid")
    return normalized


def _parse_ip_literal(hostname: str) -> IpAddress | None:
    """Standard IPv4/IPv6 literals, plus the legacy numeric IPv4 spellings
    the system resolver also accepts ("2130706433", "0x7f000001", "127.1",
    "0177.0.0.1")."""
    try:
        return ip_address(hostname.split("%", 1)[0])
    except ValueError:
        pass
    try:
        return IPv4Address(socket.inet_aton(hostname))
    except (OSError, ValueError):
        return None
