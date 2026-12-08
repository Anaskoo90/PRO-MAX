"""P0-3: client IP resolution never trusts headers from an untrusted peer (IPv4 and IPv6)."""

from __future__ import annotations

import pytest
from app.platform_core.api.client_ip import (
    UNKNOWN_CLIENT_IP,
    parse_trusted_proxies,
    resolve_client_ip,
)
from app.platform_core.configuration.settings import PlatformSettings
from cryptography.fernet import Fernet
from pydantic import ValidationError

# Two load balancers (IPv4 and IPv6) and one internal proxy tier.
PROXIES = parse_trusted_proxies(["203.0.113.10/32", "203.0.113.11/32", "2001:db8:ffff::10/128"])
LB4, LB6 = "203.0.113.10", "2001:db8:ffff::10"


# --- no proxy configured / untrusted peer -------------------------------------------------------


def test_without_trusted_proxies_the_peer_is_the_client_and_headers_are_ignored() -> None:
    assert resolve_client_ip("198.51.100.9", ["1.2.3.4"], ()) == "198.51.100.9"


@pytest.mark.parametrize("peer", ["198.51.100.9", "2001:db8::9", "203.0.113.12"])
def test_an_untrusted_peer_cannot_spoof_its_address(peer: str) -> None:
    assert resolve_client_ip(peer, ["1.2.3.4, 5.6.7.8"], PROXIES) == peer


def test_an_internal_host_that_is_not_a_listed_proxy_cannot_spoof() -> None:
    # Review C4: only the listed proxy addresses are trusted, not their neighbours.
    assert resolve_client_ip("203.0.113.99", ["1.2.3.4"], PROXIES) == "203.0.113.99"


# --- trusted proxies, IPv4 and IPv6 -------------------------------------------------------------


@pytest.mark.parametrize(
    ("peer", "client"),
    [(LB4, "198.51.100.7"), (LB6, "2001:db8:1::7"), (LB4, "2001:db8:1::7"), (LB6, "198.51.100.7")],
)
def test_a_trusted_proxy_forwards_the_real_client(peer: str, client: str) -> None:
    assert resolve_client_ip(peer, [client], PROXIES) == client


def test_entries_prepended_by_the_client_are_ignored() -> None:
    assert resolve_client_ip(LB4, ["1.1.1.1, 198.51.100.7"], PROXIES) == "198.51.100.7"
    assert resolve_client_ip(LB6, ["::1, 2001:db8:1::7"], PROXIES) == "2001:db8:1::7"


def test_multiple_trusted_hops_are_skipped_right_to_left() -> None:
    header = "9.9.9.9, 198.51.100.7, 203.0.113.11, 2001:db8:ffff::10"
    assert resolve_client_ip(LB4, [header], PROXIES) == "198.51.100.7"


def test_multiple_header_lines_are_read_as_one_list_in_order() -> None:
    assert resolve_client_ip(LB4, ["6.6.6.6", "198.51.100.7, 203.0.113.11"], PROXIES) == (
        "198.51.100.7"
    )


@pytest.mark.parametrize(
    ("hop", "client"),
    [
        ("198.51.100.7:50123", "198.51.100.7"),
        ("[2001:db8:1::7]:443", "2001:db8:1::7"),
        ("[2001:db8:1::7]", "2001:db8:1::7"),
        (" 198.51.100.7 ", "198.51.100.7"),
    ],
)
def test_hops_with_ports_or_brackets_are_understood(hop: str, client: str) -> None:
    # Review C6: these used to collapse every client onto the proxy's own address.
    assert resolve_client_ip(LB4, [hop], PROXIES) == client


@pytest.mark.parametrize(
    "bad",
    [
        "not-an-ip",
        "",
        "198.51.100.7:http",
        "[2001:db8::7",
        "2001:db8::7]:1",
        "fe80::1%eth0",
        "<script>",
        "unknown",
    ],
)
def test_a_malformed_hop_stops_the_walk_at_the_nearest_trusted_hop(bad: str) -> None:
    header = f"198.51.100.7, {bad}, 203.0.113.11"
    assert resolve_client_ip(LB4, [header], PROXIES) == "203.0.113.11"


def test_a_trusted_peer_without_the_header_is_itself_the_client() -> None:
    assert resolve_client_ip(LB4, [], PROXIES) == LB4


def test_ipv4_mapped_addresses_are_always_reported_as_ipv4() -> None:
    # Review C8: an untrusted dual-stack peer must not escape IPv4 allow/deny lists.
    assert resolve_client_ip("::ffff:198.51.100.9", [], ()) == "198.51.100.9"
    assert resolve_client_ip("::ffff:198.51.100.9", ["1.2.3.4"], PROXIES) == "198.51.100.9"
    assert resolve_client_ip("::ffff:203.0.113.10", ["198.51.100.7"], PROXIES) == "198.51.100.7"
    assert resolve_client_ip(LB4, ["::ffff:198.51.100.7"], PROXIES) == "198.51.100.7"


def test_missing_or_non_ip_peer() -> None:
    assert resolve_client_ip(None, ["1.2.3.4"], PROXIES) == UNKNOWN_CLIENT_IP
    assert resolve_client_ip("testclient", ["1.2.3.4"], PROXIES) == "testclient"


def test_a_very_long_header_is_handled_in_linear_time() -> None:
    assert resolve_client_ip(LB4, [", ".join(["203.0.113.11"] * 5000)], PROXIES) == "203.0.113.11"


# --- settings validation ------------------------------------------------------------------------


def _settings(**overrides) -> PlatformSettings:
    return PlatformSettings(_env_file=None, **overrides)  # type: ignore[call-arg]


def _production(**overrides) -> PlatformSettings:
    values = {
        "environment": "production",
        "cors_allowed_origins": ["https://app.example.com"],
        "smtp_host": "smtp.example.com",
        "smtp_start_tls": True,
        "storage_backend": "s3",
        "s3_bucket": "bucket",
        "web_app_base_url": "https://app.example.com",
        "jwt_signing_key": "p" * 40,
        "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": "q" * 40,
        # Generated per run: no key-shaped literal in the repository.
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }
    values.update(overrides)
    return _settings(**values)


def test_settings_default_trusts_no_proxy() -> None:
    assert _settings().trusted_proxy_cidrs == []


def test_settings_accept_proxy_addresses_and_small_networks() -> None:
    cidrs = ["203.0.113.10", "203.0.113.0/28", "2001:db8:ffff::10", "2001:db8:ffff::/64", "::1"]
    assert _settings(trusted_proxy_cidrs=cidrs).trusted_proxy_cidrs == cidrs


@pytest.mark.parametrize(
    "cidrs",
    [
        ["0.0.0.0/0"],
        ["::/0"],
        ["0.0.0.0/1", "128.0.0.0/1"],  # review C7: /0 split in two
        ["::/1", "8000::/1"],
        ["10.0.0.0/8"],  # review C4: a whole container network
        ["2001:db8::/32"],
        ["::ffff:0:0/96"],  # every IPv4 address, IPv4-mapped
        ["::ffff:203.0.113.10/128"],  # must be written as IPv4
        ["10.0.0.5/8"],  # host bits set: would silently trust 10.0.0.0/8
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["garbage"],
    ],
)
def test_settings_refuse_broad_ambiguous_and_invalid_networks(cidrs: list[str]) -> None:
    with pytest.raises(ValidationError):
        _settings(trusted_proxy_cidrs=cidrs)


def test_production_refuses_networks_broader_than_a_24_or_a_64_unless_explicitly_allowed() -> None:
    assert _production(trusted_proxy_cidrs=["203.0.113.0/24", "2001:db8:ffff::/64"])
    for broad in (["172.18.0.0/16"], ["2001:db8:ffff::/56"]):
        with pytest.raises(ValidationError, match="trusted_proxy_allow_broad_networks"):
            _production(trusted_proxy_cidrs=broad)
        assert _production(trusted_proxy_cidrs=broad, trusted_proxy_allow_broad_networks=True)


# --- browser session settings (C12) ---------------------------------------------------------


def test_cors_wildcard_is_refused_because_cors_runs_with_credentials() -> None:
    with pytest.raises(ValidationError, match="never"):
        _settings(cors_allowed_origins=["*"])


def test_production_requires_secure_auth_cookies() -> None:
    with pytest.raises(ValidationError, match="auth_cookie_secure"):
        _production(auth_cookie_secure=False)
    assert _production().auth_cookie_secure
    assert _production().auth_cookie_samesite == "strict"
