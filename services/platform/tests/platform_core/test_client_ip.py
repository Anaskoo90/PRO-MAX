"""P0-3: client IP resolution never trusts headers from an untrusted peer."""

from __future__ import annotations

import pytest
from app.platform_core.api.client_ip import (
    UNKNOWN_CLIENT_IP,
    parse_trusted_proxies,
    resolve_client_ip,
)
from app.platform_core.configuration.settings import PlatformSettings
from pydantic import ValidationError

PROXIES = parse_trusted_proxies(["10.0.0.0/8", "fd00::/8"])


def test_without_trusted_proxies_the_peer_is_the_client_and_headers_are_ignored() -> None:
    assert resolve_client_ip("203.0.113.9", ["1.2.3.4"], ()) == "203.0.113.9"


def test_an_untrusted_peer_cannot_spoof_its_address() -> None:
    assert resolve_client_ip("203.0.113.9", ["1.2.3.4"], PROXIES) == "203.0.113.9"


def test_a_trusted_proxy_forwards_the_real_client() -> None:
    assert resolve_client_ip("10.0.0.5", ["198.51.100.7"], PROXIES) == "198.51.100.7"


def test_entries_prepended_by_the_client_are_ignored() -> None:
    # The client sent "X-Forwarded-For: 1.1.1.1"; the proxy appended the real peer.
    assert resolve_client_ip("10.0.0.5", ["1.1.1.1, 198.51.100.7"], PROXIES) == "198.51.100.7"


def test_a_chain_of_trusted_proxies_is_skipped_right_to_left() -> None:
    header = "9.9.9.9, 198.51.100.7, 10.1.1.1, 10.2.2.2"
    assert resolve_client_ip("10.0.0.5", [header], PROXIES) == "198.51.100.7"


def test_multiple_header_lines_are_read_as_one_list_in_order() -> None:
    assert resolve_client_ip("10.0.0.5", ["6.6.6.6", "198.51.100.7, 10.1.1.1"], PROXIES) == (
        "198.51.100.7"
    )


@pytest.mark.parametrize("bad", ["not-an-ip", "", "198.51.100.7:443", "<script>"])
def test_a_malformed_hop_stops_the_walk_at_the_nearest_trusted_hop(bad: str) -> None:
    assert resolve_client_ip("10.0.0.5", [f"198.51.100.7, {bad}, 10.1.1.1"], PROXIES) == "10.1.1.1"


def test_a_trusted_peer_without_the_header_is_itself_the_client() -> None:
    assert resolve_client_ip("10.0.0.5", [], PROXIES) == "10.0.0.5"


def test_ipv6_and_ipv4_mapped_addresses() -> None:
    assert resolve_client_ip("fd00::1", ["2001:db8::42"], PROXIES) == "2001:db8::42"
    assert resolve_client_ip("::ffff:10.0.0.5", ["198.51.100.7"], PROXIES) == "198.51.100.7"
    assert resolve_client_ip("10.0.0.5", ["::ffff:198.51.100.7"], PROXIES) == "198.51.100.7"


def test_missing_or_unparseable_peer() -> None:
    assert resolve_client_ip(None, ["1.2.3.4"], PROXIES) == UNKNOWN_CLIENT_IP
    assert resolve_client_ip("testclient", ["1.2.3.4"], PROXIES) == "testclient"


def _settings(**overrides) -> PlatformSettings:
    return PlatformSettings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_settings_default_trusts_no_proxy() -> None:
    assert _settings().trusted_proxy_cidrs == []


def test_settings_accept_valid_networks() -> None:
    assert _settings(trusted_proxy_cidrs=["10.0.0.0/8", "172.18.0.2"]).trusted_proxy_cidrs == [
        "10.0.0.0/8",
        "172.18.0.2",
    ]


@pytest.mark.parametrize("cidrs", [["0.0.0.0/0"], ["::/0"], ["10.0.0.0/8", "garbage"]])
def test_settings_refuse_trust_everyone_and_invalid_networks(cidrs: list[str]) -> None:
    with pytest.raises(ValidationError):
        _settings(trusted_proxy_cidrs=cidrs)
