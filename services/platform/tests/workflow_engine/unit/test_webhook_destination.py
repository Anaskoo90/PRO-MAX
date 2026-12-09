"""Webhook destination policy (domain/webhook_destination.py).

The address list mirrors the P0-1 investigation: everything that must never
be reachable through a webhook, including the IPv6 forms that
``ipaddress.is_global`` alone reports as global (NAT64 and IPv4-compatible)."""

from __future__ import annotations

from ipaddress import ip_address

import pytest
from app.workflow_engine.domain.webhook_destination import (
    ALLOWED_WEBHOOK_PORTS,
    MAX_WEBHOOK_URL_LENGTH,
    WebhookDestinationRejected,
    is_permitted_webhook_address,
    validate_webhook_url,
)

NON_PUBLIC_ADDRESSES = [
    # IPv4
    "127.0.0.1",
    "127.255.255.254",
    "10.0.0.5",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",  # cloud metadata
    "100.64.0.1",  # carrier-grade NAT
    "0.0.0.0",
    "255.255.255.255",
    "198.18.0.1",
    "192.0.0.170",
    "192.0.2.1",
    "240.0.0.1",
    "224.0.0.1",
    "239.255.255.250",  # multicast (is_global is True for 224.0.0.1)
    # IPv6
    "::1",
    "::",
    "fe80::1",
    "fc00::1",
    "fd12:3456::1",
    "ff02::1",
    "ff0e::1",
    "2001:db8::1",
    # IPv4-mapped IPv6 - unwrapped and judged as IPv4
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::ffff:10.0.0.5",
    # IPv4-embedding IPv6 ranges, refused outright
    "::127.0.0.1",  # IPv4-compatible; is_global is True in CPython
    "::8.8.8.8",
    "64:ff9b::a9fe:a9fe",  # NAT64 -> 169.254.169.254; is_global is True in CPython
    "64:ff9b::808:808",  # NAT64 -> 8.8.8.8, still refused: no translation through NAT64
    "64:ff9b:1::a9fe:a9fe",
    "2002:a9fe:a9fe::1",  # 6to4
    "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
    # found in the post-implementation review: is_global is True for these
    "::ffff:0:7f00:1",  # IPv4-translated (SIIT) -> 127.0.0.1
    "::ffff:0:a9fe:a9fe",  # IPv4-translated (SIIT) -> 169.254.169.254
    "fec0::1",  # deprecated site-local
    "2001:20::1",  # ORCHIDv2
    "3fff::1",  # documentation (RFC 9637)
    "5f00::1",  # SRv6 SIDs
    "100::1",  # discard-only
]

PUBLIC_ADDRESSES = [
    "8.8.8.8",
    "93.184.216.34",
    "1.1.1.1",
    "2606:4700:4700::1111",
    "2a00:1450:4001::200e",
    "::ffff:8.8.8.8",
]


@pytest.mark.parametrize("address", NON_PUBLIC_ADDRESSES)
def test_non_public_addresses_are_not_permitted(address: str) -> None:
    assert is_permitted_webhook_address(ip_address(address)) is False


@pytest.mark.parametrize("address", PUBLIC_ADDRESSES)
def test_public_unicast_addresses_are_permitted(address: str) -> None:
    assert is_permitted_webhook_address(ip_address(address)) is True


def test_only_https_port_443_is_allowed_by_default() -> None:
    assert frozenset({443}) == ALLOWED_WEBHOOK_PORTS


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.example.com/events",
        "https://hooks.example.com:443/events?x=1",
        "https://HOOKS.Example.COM./events",
        "https://8.8.8.8/events",
        "https://[2606:4700:4700::1111]/events",
        "https://bücher.example/events",
    ],
)
def test_deliverable_urls_are_accepted(url: str) -> None:
    validate_webhook_url(url)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (None, "url_missing"),
        ("", "url_missing"),
        (42, "url_missing"),
        ("https://hooks.example.com/" + "a" * MAX_WEBHOOK_URL_LENGTH, "url_too_long"),
        ("http://hooks.example.com/events", "scheme_not_https"),
        ("ftp://hooks.example.com/events", "scheme_not_https"),
        ("//hooks.example.com/events", "scheme_not_https"),
        ("not-a-url", "scheme_not_https"),
        ("https:///events", "scheme_not_https"),
        ("https://user:pw@hooks.example.com/events", "credentials_not_allowed"),
        ("https://user@hooks.example.com/events", "credentials_not_allowed"),
        ("https://8.8.8.8\\@127.0.0.1/events", "url_invalid"),
        ("https://hooks.example.com /events", "url_invalid"),
        ("https://hooks.example.com/\r\nevents", "url_invalid"),
        ("https://hooks.example.com:99999/events", "url_invalid"),
        ("https://hooks.example.com:80/events", "port_not_allowed"),
        ("https://hooks.example.com:8443/events", "port_not_allowed"),
        ("https://hooks.example.com:6379/events", "port_not_allowed"),
        ("https://hooks.example.com:0/events", "port_not_allowed"),
        ("https://localhost/events", "destination_not_permitted"),
        ("https://LOCALHOST./events", "destination_not_permitted"),
        ("https://api.localhost/events", "destination_not_permitted"),
        ("https://printer.local/events", "destination_not_permitted"),
        ("https://db.internal/events", "destination_not_permitted"),
        ("https://127.0.0.1/events", "destination_not_permitted"),
        ("https://169.254.169.254/latest/meta-data", "destination_not_permitted"),
        ("https://2130706433/events", "destination_not_permitted"),  # decimal 127.0.0.1
        ("https://0x7f000001/events", "destination_not_permitted"),  # hex 127.0.0.1
        ("https://127.1/events", "destination_not_permitted"),  # short form
        ("https://0177.0.0.1/events", "destination_not_permitted"),  # octal
        ("https://0/events", "destination_not_permitted"),
        ("https://[::1]/events", "destination_not_permitted"),
        ("https://[::ffff:127.0.0.1]/events", "destination_not_permitted"),
        ("https://[::ffff:7f00:1]/events", "destination_not_permitted"),
        ("https://[::127.0.0.1]/events", "destination_not_permitted"),
        ("https://[64:ff9b::a9fe:a9fe]/events", "destination_not_permitted"),
        ("https://[fe80::1%25eth0]/events", "url_invalid"),  # zone IDs: "%" is never accepted
        ("https://[::ffff:127.0.0.1%25lo]/events", "url_invalid"),
        # parser-confusion forms found in the adversarial review
        ("https://%31%32%37.0.0.1/events", "url_invalid"),  # percent-encoded 127.0.0.1
        ("https://localhost%00.evil.example/events", "url_invalid"),
        ("https://evil.example%2f@127.0.0.1/events", "credentials_not_allowed"),
        ("https://127.0.0.1%2f@evil.example/events", "credentials_not_allowed"),
        (
            "https://\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54/events",
            "destination_not_permitted",
        ),  # fullwidth "localhost"
        ("https://127.0.0.1./events", "destination_not_permitted"),  # trailing dot
        ("https://0x7f.1/events", "destination_not_permitted"),
        ("https://[0:0:0:0:0:ffff:7f00:1]/events", "destination_not_permitted"),
        ("HTTPS://127.0.0.1/events", "destination_not_permitted"),
        ("https:/127.0.0.1/events", "scheme_not_https"),
        ("https://host_with space.example/events", "url_invalid"),
        ("https://exa$mple.com/events", "url_invalid"),
        ("https://224.0.0.1/events", "destination_not_permitted"),
    ],
)
def test_undeliverable_urls_are_rejected_with_a_fixed_reason(url: object, reason: str) -> None:
    with pytest.raises(WebhookDestinationRejected) as exc_info:
        validate_webhook_url(url)
    assert exc_info.value.reason == reason
    assert "example" not in str(exc_info.value)  # the URL never leaks into the reason
