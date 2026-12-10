"""Connection settings and secrets that satisfy the staging/production rules (TLS,
certificate verification, real credentials, random secrets).

The passwords are generated per call and the database CA certificate per test run, so no
credential-shaped literal lives in the repository (the same reason the test
field-encryption keys are generated at runtime).
"""

from __future__ import annotations

import datetime
import functools
import pathlib
import secrets
import tempfile

from app.platform_core.configuration.secret_strength import generated_secret_problems
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def make_ca(
    common_name: str = "GuildDesk test CA",
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """A self-signed CA certificate and its key, valid for one day."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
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
        .sign(key, hashes.SHA256())
    )
    return certificate, key


def pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


@functools.cache
def production_ca_file() -> str:
    """Path of a CA certificate file for PGSSLROOTCERT, created once per test run."""
    directory = pathlib.Path(tempfile.mkdtemp(prefix="guilddesk-test-ca-"))
    path = directory / "root.crt"
    path.write_bytes(pem(make_ca()[0]))
    return str(path)


def production_connection_env() -> dict[str, str]:
    """DATABASE_URL, REDIS_URL, RABBITMQ_URL and PGSSLROOTCERT as staging/production accept
    them."""
    database = secrets.token_urlsafe(24)
    redis = secrets.token_urlsafe(24)
    rabbitmq = secrets.token_urlsafe(24)
    return {
        "DATABASE_URL": (
            f"postgresql+asyncpg://guilddesk_app:{database}@db.internal:5432/guilddesk"
            "?ssl=verify-full"
        ),
        "REDIS_URL": f"rediss://:{redis}@redis.internal:6380/0",
        "RABBITMQ_URL": f"amqps://guilddesk_app:{rabbitmq}@rabbitmq.internal:5671/",
        "PGSSLROOTCERT": production_ca_file(),
    }


def production_connection_settings() -> dict[str, str]:
    """The URLs as PlatformSettings keyword arguments. PGSSLROOTCERT is an environment
    variable read by asyncpg (and by the startup check), not a setting: tests that pass
    these use the production_ca fixture pattern (monkeypatch PGSSLROOTCERT)."""
    env = production_connection_env()
    return {name.lower(): env[name] for name in ("DATABASE_URL", "REDIS_URL", "RABBITMQ_URL")}


def strong_secret() -> str:
    """A random secret that staging/production accept (secret_strength.py).

    About 1 in 10,000 random values contains a placeholder word and is refused; those are
    skipped here so tests stay deterministic."""
    while True:
        value = secrets.token_urlsafe(32)
        if not generated_secret_problems("secret", value):
            return value


def production_secret_env() -> dict[str, str]:
    """JWT signing key, token pepper and field-encryption key as staging/production accept
    them, generated per call: no secret-shaped literal lives in the repository."""
    return {
        "GUILDDESK_SECRET_JWT_SIGNING_KEY": strong_secret(),
        "GUILDDESK_SECRET_TOKEN_HASH_PEPPER": strong_secret(),
        "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
    }
