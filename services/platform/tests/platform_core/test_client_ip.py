"""P0-3: client IP resolution never trusts headers from an untrusted peer (IPv4 and IPv6)."""

from __future__ import annotations

import json
import pathlib
import re
import shlex

import pytest
from app.platform_core.api.client_ip import (
    UNKNOWN_CLIENT_IP,
    parse_trusted_proxies,
    resolve_client_ip,
)
from app.platform_core.configuration.settings import PlatformSettings
from cryptography.fernet import Fernet
from pydantic import ValidationError

from tests.production_connections import (
    production_ca_file,
    production_connection_settings,
    strong_secret,
)


@pytest.fixture(autouse=True)
def _production_database_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    # Staging/production require a loadable CA for the database (PGSSLROOTCERT).
    monkeypatch.setenv("PGSSLROOTCERT", production_ca_file())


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


@pytest.mark.parametrize("bad", ["unknown", "", "_hidden", "garbage"])
def test_a_bad_entry_written_by_a_trusted_proxy_resolves_to_that_proxy_never_to_a_client_value(
    bad: str,
) -> None:
    # Review L3: the proxy itself wrote a non-address (nginx "unknown", an obfuscated
    # identifier). The walk stops there and the request is counted under that proxy. It never
    # falls through to the client-written values on the left, which could be anything.
    header = f"6.6.6.6, 198.51.100.7, {bad}"
    assert resolve_client_ip(LB4, [header], PROXIES) == LB4
    assert resolve_client_ip(LB4, ["6.6.6.6, 198.51.100.7", bad], PROXIES) == LB4
    # A bad entry the client wrote (left of the address the proxy appended) changes nothing.
    assert resolve_client_ip(LB4, [f"{bad}, 198.51.100.7"], PROXIES) == "198.51.100.7"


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
        "GUILDDESK_SECRET_JWT_SIGNING_KEY": strong_secret(),
        "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": strong_secret(),
        # Generated per run: no key-shaped literal in the repository.
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }
    values.update(production_connection_settings())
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


@pytest.mark.parametrize(
    ("scoped", "plain"),
    [
        ("fe80::1%eth0", "fe80::1"),
        ("fe80::1%eth0/128", "fe80::1/128"),
        ("fe80::%1/64", "fe80::/64"),
        ("2001:db8:ffff::10%lo", "2001:db8:ffff::10"),
    ],
)
def test_settings_refuse_ipv6_zone_indexes_instead_of_ignoring_them(
    scoped: str, plain: str
) -> None:
    # Review L2: membership checks ignore the zone, so "fe80::1%eth0" would trust fe80::1 on
    # every interface. The same address without the zone is still accepted.
    with pytest.raises(ValidationError, match="zone index"):
        _settings(trusted_proxy_cidrs=[scoped])
    with pytest.raises(ValueError, match="zone index"):
        parse_trusted_proxies([scoped])
    assert _settings(trusted_proxy_cidrs=[plain]).trusted_proxy_cidrs == [plain]


# --- how uvicorn is started (review L1) -----------------------------------------------------------

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]


def _uvicorn_args(command: str) -> list[str]:
    args = shlex.split(command)
    return args[args.index("uvicorn") + 1 :]


def _task_commands(task: str) -> list[str]:
    text = (_REPO_ROOT / "Taskfile.yml").read_text(encoding="utf-8")
    block = re.search(rf"^  {re.escape(task)}:\n((?:    .*\n|\s*\n)+)", text, re.M)
    assert block, f"task {task} not found in Taskfile.yml"
    return [m.group(1) for m in re.finditer(r"^\s+- (.+)$", block.group(1), re.M)]


def _assert_uvicorn_ignores_proxy_headers(args: list[str]) -> None:
    # uvicorn trusts X-Forwarded-For from 127.0.0.1 by default and rewrites the peer before
    # client_ip.py sees it, so every way the API is started must switch that off.
    assert "--no-proxy-headers" in args
    assert "--proxy-headers" not in args
    assert not any(a.startswith("--forwarded-allow-ips") for a in args)


def test_the_local_dev_api_task_disables_uvicorn_proxy_headers() -> None:
    commands = [c for c in _task_commands("dev:api") if "uvicorn" in c]
    assert commands, "dev:api no longer starts uvicorn"
    for command in commands:
        _assert_uvicorn_ignores_proxy_headers(_uvicorn_args(command))


def test_the_container_image_disables_uvicorn_proxy_headers() -> None:
    dockerfile = (_REPO_ROOT / "services/platform/Dockerfile").read_text(encoding="utf-8")
    cmd = re.search(r"^CMD (\[.*\])$", dockerfile, re.M)
    assert cmd, "Dockerfile CMD not found"
    args = json.loads(cmd.group(1))
    _assert_uvicorn_ignores_proxy_headers(args[args.index("uvicorn") + 1 :])
