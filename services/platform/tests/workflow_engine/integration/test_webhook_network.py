"""Real-socket regression tests for the webhook DNS-rebinding fix (P0-1).

No database and no outbound traffic: every real connection goes to a
listener on 127.0.0.1, and any attempt to reach a non-loopback address is
recorded and refused by the test's inner backend instead of leaving the host.

* The control test shows the harness genuinely reproduces DNS rebinding:
  the old "validate the name, then let the client resolve it again" pattern
  reaches an internal listener.
* The pinned transport, given the same rebinding DNS, never does.
* TLS is verified against the original hostname even though the socket is
  opened to a pinned IP literal (matching certificate succeeds, mismatching
  certificate fails).
* The production wiring (system resolver, default backend) is pinned too.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import http.server
import socket
import ssl
import threading
from collections.abc import Iterator
from ipaddress import ip_address
from pathlib import Path

import httpcore
import httpx
import pytest
from app.workflow_engine.domain.exceptions import WebhookExecutionFailedError
from app.workflow_engine.domain.webhook_destination import is_permitted_webhook_address
from app.workflow_engine.infrastructure.webhook_egress import (
    PinnedPublicNetworkBackend,
    PinnedPublicTransport,
)
from app.workflow_engine.infrastructure.webhook_executor import HttpxWebhookExecutor
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

pytestmark = pytest.mark.asyncio

PUBLIC_IP = "93.184.216.34"
LOOPBACK = "127.0.0.1"


# --- helpers ---------------------------------------------------------------


class LoopbackOnlyBackend(httpcore.AnyIOBackend):
    """Real sockets, but only to 127.0.0.1; anything else is recorded and
    refused so the tests never generate outbound traffic."""

    def __init__(self) -> None:
        self.attempts: list[str] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.attempts.append(host)
        if host != LOOPBACK:
            raise httpcore.ConnectError(f"test harness: no outbound connection to {host}")
        return await super().connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )


class NameResolvingBackend(httpcore.AsyncNetworkBackend):
    """The vulnerable pattern: resolve the name again at connect time."""

    def __init__(self, resolver, inner: httpcore.AsyncNetworkBackend) -> None:
        self._resolver = resolver
        self._inner = inner

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = await self._resolver(host, port)
        return await self._inner.connect_tcp(str(addresses[0]), port, timeout=timeout)

    async def sleep(self, seconds: float) -> None:
        return None


def rebinding_resolver():
    """First answer public, every later answer loopback."""
    calls: list[str] = []

    async def resolve(host: str, port: int):
        calls.append(host)
        return [ip_address(PUBLIC_IP if len(calls) == 1 else LOOPBACK)]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


class AcceptCounter:
    """A plain TCP listener standing in for an internal service."""

    def __init__(self) -> None:
        self._sock = socket.socket()
        self._sock.bind((LOOPBACK, 0))
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self.accepted = 0
        self.first_bytes = b""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (TimeoutError, OSError):
                continue
            self.accepted += 1
            conn.settimeout(1)
            with contextlib.suppress(OSError):
                self.first_bytes = self.first_bytes or conn.recv(16)
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self._sock.close()


@pytest.fixture
def internal_service() -> Iterator[AcceptCounter]:
    listener = AcceptCounter()
    yield listener
    listener.close()


def _write_test_pki(directory: Path) -> tuple[Path, Path, Path]:
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "GuildDesk webhook test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "good.test")]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("good.test")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca_path, cert_path, key_path = (
        directory / "ca.pem",
        directory / "leaf.pem",
        directory / "leaf.key",
    )
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_path, cert_path, key_path


class TlsWebhookReceiver:
    """HTTPS server on 127.0.0.1 holding a certificate for good.test only."""

    def __init__(self, directory: Path) -> None:
        ca_path, cert_path, key_path = _write_test_pki(directory)
        self.requests: list[tuple[str, bytes]] = []
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                receiver.requests.append((self.headers.get("Host", ""), body))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args) -> None:
                return None

        self._server = http.server.ThreadingHTTPServer((LOOPBACK, 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        self.port = self._server.server_address[1]
        self.client_context = ssl.create_default_context(cafile=str(ca_path))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def tls_receiver(tmp_path: Path) -> Iterator[TlsWebhookReceiver]:
    receiver = TlsWebhookReceiver(tmp_path)
    yield receiver
    receiver.close()


async def _always_loopback(host: str, port: int):
    return [ip_address(LOOPBACK)]


# --- DNS rebinding -----------------------------------------------------------


async def test_control_the_old_validate_then_resolve_pattern_reaches_the_internal_service(
    internal_service: AcceptCounter,
) -> None:
    """Proves the harness reproduces the original vulnerability."""
    resolver = rebinding_resolver()
    host = "rebind.attacker.example"

    # Old pre-flight: resolve once, require every answer to be public.
    assert all(is_permitted_webhook_address(a) for a in await resolver(host, internal_service.port))
    # Old send: the client resolves the name again at connect time.
    transport = httpx.AsyncHTTPTransport(retries=0)
    transport._pool = httpcore.AsyncConnectionPool(
        network_backend=NameResolvingBackend(resolver, LoopbackOnlyBackend())
    )
    async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=3) as client:
        with pytest.raises(httpx.HTTPError):
            await client.post(f"https://{host}:{internal_service.port}/hook", json={})

    assert internal_service.accepted == 1
    assert internal_service.first_bytes[:1] == b"\x16"  # a TLS ClientHello reached it


async def test_pinned_transport_never_reaches_the_internal_service_under_rebinding(
    internal_service: AcceptCounter,
) -> None:
    resolver = rebinding_resolver()
    inner = LoopbackOnlyBackend()
    backend = PinnedPublicNetworkBackend(
        resolver=resolver, allowed_ports={internal_service.port}, inner=inner
    )

    async with httpx.AsyncClient(
        transport=PinnedPublicTransport(backend=backend), trust_env=False, timeout=3
    ) as client:
        with pytest.raises(httpx.ConnectError):
            await client.post(
                f"https://rebind.attacker.example:{internal_service.port}/hook", json={}
            )

    assert len(resolver.calls) == 1
    assert inner.attempts == [PUBLIC_IP]
    assert internal_service.accepted == 0


async def test_default_executor_wiring_resolves_once_through_the_system_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production path: real ``resolve_addresses`` (getaddrinfo) and the real
    AnyIO backend class, with system DNS replaced by a rebinding answer."""
    lookups: list[str] = []
    real_getaddrinfo = socket.getaddrinfo

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name != "rebind.attacker.example":
            return real_getaddrinfo(host, port, *args, **kwargs)
        lookups.append(name)
        address = PUBLIC_IP if len(lookups) == 1 else LOOPBACK
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, int(port)))]

    connect_attempts: list[tuple[str, int]] = []

    async def recording_connect(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        connect_attempts.append((host, port))
        raise httpcore.ConnectError("test harness: no outbound connection")

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", recording_connect)

    with pytest.raises(WebhookExecutionFailedError, match="request failed"):
        await HttpxWebhookExecutor().execute(url="https://rebind.attacker.example/hook", payload={})

    assert lookups == ["rebind.attacker.example"]
    assert connect_attempts == [(PUBLIC_IP, 443)]


# --- TLS on a pinned connection ------------------------------------------------


async def test_tls_certificate_is_verified_against_the_hostname_while_connected_to_the_pinned_ip(
    tls_receiver: TlsWebhookReceiver,
) -> None:
    inner = LoopbackOnlyBackend()
    backend = PinnedPublicNetworkBackend(
        resolver=_always_loopback,
        allowed_ports={tls_receiver.port},
        is_permitted=lambda address: (
            address == ip_address(LOOPBACK)
        ),  # test-only policy: allow the local receiver
        inner=inner,
    )
    transport = PinnedPublicTransport(backend=backend, verify=tls_receiver.client_context)

    async with httpx.AsyncClient(
        transport=transport, trust_env=False, follow_redirects=False, timeout=5
    ) as client:
        response = await client.post(
            f"https://good.test:{tls_receiver.port}/hook", json={"ok": True}
        )

    assert response.status_code == 204
    assert inner.attempts == [LOOPBACK]
    assert tls_receiver.requests == [(f"good.test:{tls_receiver.port}", b'{"ok":true}')]


async def test_tls_hostname_mismatch_fails_even_though_the_pinned_ip_is_reachable(
    tls_receiver: TlsWebhookReceiver,
) -> None:
    inner = LoopbackOnlyBackend()
    backend = PinnedPublicNetworkBackend(
        resolver=_always_loopback,
        allowed_ports={tls_receiver.port},
        is_permitted=lambda address: address == ip_address(LOOPBACK),
        inner=inner,
    )
    transport = PinnedPublicTransport(backend=backend, verify=tls_receiver.client_context)

    async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=5) as client:
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED|hostname"):
            await client.post(f"https://evil.test:{tls_receiver.port}/hook", json={})

    assert inner.attempts == [LOOPBACK]
    assert tls_receiver.requests == []


async def test_untrusted_certificate_fails_with_default_trust_store(
    tls_receiver: TlsWebhookReceiver,
) -> None:
    backend = PinnedPublicNetworkBackend(
        resolver=_always_loopback,
        allowed_ports={tls_receiver.port},
        is_permitted=lambda address: address == ip_address(LOOPBACK),
        inner=LoopbackOnlyBackend(),
    )
    async with httpx.AsyncClient(
        transport=PinnedPublicTransport(backend=backend), trust_env=False, timeout=5
    ) as client:
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            await client.post(f"https://good.test:{tls_receiver.port}/hook", json={})
    assert tls_receiver.requests == []


# --- one connection deadline across TCP and TLS (review finding M1) -------------


class SilentServer:
    """Accepts TCP connections and never answers: a TLS handshake hangs."""

    def __init__(self) -> None:
        self._sock = socket.socket()
        self._sock.bind((LOOPBACK, 0))
        self._sock.listen(8)
        self.port = self._sock.getsockname()[1]
        self._held: list[socket.socket] = []
        self._sock.settimeout(0.2)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (TimeoutError, OSError):
                continue
            self._held.append(conn)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        for conn in self._held:
            conn.close()
        self._sock.close()


class SlowRouteLoopbackBackend(LoopbackOnlyBackend):
    """Real loopback sockets, reached only after ``delay`` (a slow route)."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self._delay = delay

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        await asyncio.sleep(self._delay)
        return await super().connect_tcp(host, port, timeout=timeout)


async def test_slow_tcp_plus_silent_tls_server_share_one_connect_deadline() -> None:
    """With a 0.35 s route and a server that never completes the handshake,
    the request fails at the 0.5 s connect deadline. Previously httpcore gave
    the handshake a fresh full timeout: 0.35 + 0.5 s."""
    server = SilentServer()
    try:
        backend = PinnedPublicNetworkBackend(
            resolver=_always_loopback,
            allowed_ports={server.port},
            is_permitted=lambda address: address == ip_address(LOOPBACK),
            inner=SlowRouteLoopbackBackend(delay=0.35),
        )
        timeout = httpx.Timeout(10.0, connect=0.5)
        transport = PinnedPublicTransport(backend=backend)
        client = httpx.AsyncClient(transport=transport, trust_env=False, timeout=timeout)
        async with client:
            started = asyncio.get_running_loop().time()
            with pytest.raises(httpx.ConnectTimeout):
                await client.post(f"https://good.test:{server.port}/hook", json={})
            elapsed = asyncio.get_running_loop().time() - started
        assert elapsed < 0.5 + 0.2, elapsed
    finally:
        server.close()
