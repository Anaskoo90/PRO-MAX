"""Certificate verification against a real PostgreSQL server with TLS, through the same path
the application uses (SQLAlchemy create_async_engine -> asyncpg, CA from PGSSLROOTCERT).

Starts throwaway PostgreSQL clusters in a temporary directory with a test CA generated here.
Needs the PostgreSQL server binaries (initdb, pg_ctl) and a non-root user (PostgreSQL refuses
to run as root); otherwise the module is skipped with the reason.
"""

from __future__ import annotations

import asyncio
import datetime
import glob
import os
import pathlib
import shutil
import socket
import subprocess

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.production_connections import make_ca, pem


def _pg_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidates = sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}"))
    return candidates[-1] if candidates else None


INITDB, PG_CTL = _pg_bin("initdb"), _pg_bin("pg_ctl")

pytestmark = [
    pytest.mark.skipif(not (INITDB and PG_CTL), reason="PostgreSQL server binaries not installed"),
    pytest.mark.skipif(os.geteuid() == 0, reason="PostgreSQL refuses to run as root"),
]


def _server_cert(ca_cert, ca_key, directory: pathlib.Path) -> tuple[str, str]:
    """Server certificate for DNS name 'localhost' only (not the IP 127.0.0.1)."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    cert_path, key_path = directory / "server.crt", directory / "server.key"
    cert_path.write_bytes(pem(cert))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    return str(cert_path), str(key_path)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_cluster(directory: pathlib.Path, *, tls: tuple[str, str] | None) -> tuple[int, str]:
    data = directory / "data"
    subprocess.run(
        [INITDB, "-D", str(data), "-U", "postgres", "--auth=trust", "-E", "UTF8"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    port = _free_port()
    settings = [
        "listen_addresses = '127.0.0.1'",
        f"port = {port}",
        f"unix_socket_directories = '{directory}'",
    ]
    if tls:
        settings += ["ssl = on", f"ssl_cert_file = '{tls[0]}'", f"ssl_key_file = '{tls[1]}'"]
    with open(data / "postgresql.conf", "a", encoding="utf-8") as conf:
        conf.write("\n".join(settings) + "\n")
    hba = "hostssl all all 127.0.0.1/32 trust\n" if tls else "host all all 127.0.0.1/32 trust\n"
    (data / "pg_hba.conf").write_text("local all all trust\n" + hba, encoding="utf-8")
    subprocess.run(
        [PG_CTL, "-D", str(data), "-l", str(directory / "log"), "-w", "start"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return port, str(data)


@pytest.fixture(scope="module")
def clusters(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("pgtls")
    ca_cert, ca_key = make_ca("GuildDesk TLS test CA")
    other_ca, _ = make_ca("Some other CA")
    (root / "ca.crt").write_bytes(pem(ca_cert))
    (root / "other-ca.crt").write_bytes(pem(other_ca))
    (root / "tls").mkdir()
    (root / "plain").mkdir()
    tls_port, tls_data = _start_cluster(
        root / "tls", tls=_server_cert(ca_cert, ca_key, root / "tls")
    )
    plain_port, plain_data = _start_cluster(root / "plain", tls=None)
    try:
        yield {
            "ca": str(root / "ca.crt"),
            "other_ca": str(root / "other-ca.crt"),
            "tls_port": tls_port,
            "plain_port": plain_port,
        }
    finally:
        for data in (tls_data, plain_data):
            subprocess.run([PG_CTL, "-D", data, "-m", "immediate", "stop"], capture_output=True)


def _connect(host: str, port: int, mode: str) -> str:
    """Connect exactly as the application does; returns 'connected' or the error class."""

    async def attempt() -> str:
        engine = create_async_engine(
            f"postgresql+asyncpg://postgres@{host}:{port}/postgres?ssl={mode}"
        )
        try:
            async with engine.connect() as connection:
                tls = await connection.scalar(
                    text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
                )
            return "connected over TLS" if tls else "connected WITHOUT TLS"
        except Exception as exc:  # noqa: BLE001 - the error type is the result
            return type(exc).__name__
        finally:
            await engine.dispose()

    return asyncio.run(asyncio.wait_for(attempt(), timeout=30))


@pytest.mark.parametrize("mode", ["verify-full", "verify-ca"])
def test_the_right_ca_and_hostname_connect_over_tls(clusters, monkeypatch, mode: str) -> None:
    monkeypatch.setenv("PGSSLROOTCERT", clusters["ca"])
    assert _connect("localhost", clusters["tls_port"], mode) == "connected over TLS"


@pytest.mark.parametrize("mode", ["verify-full", "verify-ca"])
def test_a_certificate_from_another_ca_is_refused(clusters, monkeypatch, mode: str) -> None:
    monkeypatch.setenv("PGSSLROOTCERT", clusters["other_ca"])
    assert _connect("localhost", clusters["tls_port"], mode) == "SSLCertVerificationError"


def test_verify_full_refuses_a_host_name_not_on_the_certificate(clusters, monkeypatch) -> None:
    # The certificate names 'localhost' only; 127.0.0.1 is the same server but not that name.
    monkeypatch.setenv("PGSSLROOTCERT", clusters["ca"])
    assert _connect("127.0.0.1", clusters["tls_port"], "verify-full") == "SSLCertVerificationError"
    # verify-ca checks the certificate but not the name, so the same connection succeeds.
    assert _connect("127.0.0.1", clusters["tls_port"], "verify-ca") == "connected over TLS"


@pytest.mark.parametrize("mode", ["verify-full", "verify-ca"])
def test_a_server_without_tls_is_refused(clusters, monkeypatch, mode: str) -> None:
    monkeypatch.setenv("PGSSLROOTCERT", clusters["ca"])
    result = _connect("localhost", clusters["plain_port"], mode)
    assert result != "connected WITHOUT TLS" and not result.startswith("connected")


def test_require_without_a_ca_would_connect_to_any_server(clusters, monkeypatch, tmp_path) -> None:
    """Why staging/production refuse ssl=require: with no CA available it does not verify at
    all and accepts a certificate from any CA."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert _connect("127.0.0.1", clusters["tls_port"], "require") == "connected over TLS"
