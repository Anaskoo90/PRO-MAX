"""Create the pilot's certificates and secrets, once, inside the pilot_secrets volume.

Runs as root in the platform image (it already ships `cryptography`). It never prints a
secret: only file names and what it did. Run again, it changes nothing unless a file is
missing, so a restart keeps every password and the data that depends on them.

Layout (each service mounts only its own folder, read-only):

  ca/ca.crt                       public CA certificate (the CA key is never written)
  postgres/{server.crt,server.key,password,pg_hba.conf}        owner 999 (postgres)
  redis/{server.crt,server.key,password,redis.conf}            owner 999 (redis)
  rabbitmq/{server.crt,server.key,rabbitmq.conf}               owner 999 (rabbitmq)
  minio/certs/{public.crt,private.key,CAs/},minio/{access_key,secret_key}   owner root
  mailpit/{server.crt,server.key}                              owner root
  app/<setting files>             owner guilddesk (the API image user)
  bot/service_secret              owner guilddesk (same user in the bot image)
  public/                         writable by guilddesk: the tunnel URL lands here
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import pwd
import secrets
import sys
from pathlib import Path

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(os.environ.get("PILOT_SECRETS_DIR", "/pilot"))
SERVICE_UID = 999  # postgres, redis and rabbitmq images all run as uid/gid 999
VALIDITY = dt.timedelta(days=825)
MARKER = ".initialized-v1"

# service folder -> DNS names in its certificate (the Compose service name first)
SERVICES = {
    "postgres": ["postgres", "localhost"],
    "redis": ["redis", "localhost"],
    "rabbitmq": ["rabbitmq", "localhost"],
    "minio": ["minio", "localhost"],
    "mailpit": ["mailpit", "localhost"],
}


def _app_user() -> tuple[int, int]:
    entry = pwd.getpwnam("guilddesk")
    return entry.pw_uid, entry.pw_gid


def _write(path: Path, data: bytes | str, *, uid: int, gid: int, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode() if isinstance(data, str) else data
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
    os.chown(tmp, uid, gid)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _dir(path: Path, *, uid: int, gid: int, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _make_ca() -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "GuildDesk pilot local CA")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + VALIDITY)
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
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _make_leaf(
    ca_key: ec.EllipticCurvePrivateKey, ca_cert: x509.Certificate, names: list[str]
) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    alt = [x509.DNSName(n) for n in names] + [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + VALIDITY)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), _key_pem(key)


def _secret() -> str:
    # 64 hex characters: passes the generated-secret rules and is safe inside URLs.
    return secrets.token_hex(32)


def initialise(root: Path) -> None:
    app_uid, app_gid = _app_user()
    _dir(root, uid=0, gid=0, mode=0o755)

    ca_key, ca_cert = _make_ca()
    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    _dir(root / "ca", uid=0, gid=0, mode=0o755)
    _write(root / "ca" / "ca.crt", ca_pem, uid=0, gid=0, mode=0o644)

    leaves = {svc: _make_leaf(ca_key, ca_cert, names) for svc, names in SERVICES.items()}
    del ca_key  # the CA signs only these certificates; its key is never stored

    pg_password, redis_password, amqp_password = _secret(), _secret(), _secret()
    s3_access, s3_secret = _secret()[:32], _secret()

    # PostgreSQL: TLS-only network logins (hostssl); the local socket stays for the image's
    # own init scripts and health check, as in the official image.
    svc = root / "postgres"
    _dir(svc, uid=SERVICE_UID, gid=SERVICE_UID, mode=0o700)
    _write(svc / "server.crt", leaves["postgres"][0], uid=SERVICE_UID, gid=SERVICE_UID, mode=0o644)
    _write(svc / "server.key", leaves["postgres"][1], uid=SERVICE_UID, gid=SERVICE_UID, mode=0o600)
    _write(svc / "password", pg_password, uid=SERVICE_UID, gid=SERVICE_UID, mode=0o600)
    _write(
        svc / "pg_hba.conf",
        "local all all trust\n"
        "hostssl all all 0.0.0.0/0 scram-sha-256\n"
        "hostssl all all ::/0 scram-sha-256\n",
        uid=SERVICE_UID,
        gid=SERVICE_UID,
        mode=0o600,
    )

    svc = root / "redis"
    _dir(svc, uid=SERVICE_UID, gid=SERVICE_UID, mode=0o700)
    _write(svc / "server.crt", leaves["redis"][0], uid=SERVICE_UID, gid=SERVICE_UID, mode=0o644)
    _write(svc / "server.key", leaves["redis"][1], uid=SERVICE_UID, gid=SERVICE_UID, mode=0o600)
    _write(svc / "password", redis_password, uid=SERVICE_UID, gid=SERVICE_UID, mode=0o600)
    _write(
        svc / "redis.conf",
        "port 0\n"
        "tls-port 6379\n"
        "tls-cert-file /pilot/redis/server.crt\n"
        "tls-key-file /pilot/redis/server.key\n"
        "tls-ca-cert-file /pilot/ca/ca.crt\n"
        "tls-auth-clients no\n"
        'tls-protocols "TLSv1.2 TLSv1.3"\n'
        f"requirepass {redis_password}\n"
        "dir /data\n",
        uid=SERVICE_UID,
        gid=SERVICE_UID,
        mode=0o600,
    )

    svc = root / "rabbitmq"
    _dir(svc, uid=SERVICE_UID, gid=SERVICE_UID, mode=0o700)
    _write(svc / "server.crt", leaves["rabbitmq"][0], uid=SERVICE_UID, gid=SERVICE_UID, mode=0o644)
    _write(svc / "server.key", leaves["rabbitmq"][1], uid=SERVICE_UID, gid=SERVICE_UID, mode=0o600)
    _write(
        svc / "rabbitmq.conf",
        "listeners.tcp = none\n"
        "listeners.ssl.default = 5671\n"
        "ssl_options.cacertfile = /pilot/ca/ca.crt\n"
        "ssl_options.certfile = /pilot/rabbitmq/server.crt\n"
        "ssl_options.keyfile = /pilot/rabbitmq/server.key\n"
        "ssl_options.verify = verify_none\n"
        "ssl_options.fail_if_no_peer_cert = false\n"
        "ssl_options.versions.1 = tlsv1.3\n"
        "ssl_options.versions.2 = tlsv1.2\n"
        "default_user = guilddesk_pilot\n"
        f"default_pass = {amqp_password}\n"
        "loopback_users = none\n",
        uid=SERVICE_UID,
        gid=SERVICE_UID,
        mode=0o600,
    )

    svc = root / "minio"
    _dir(svc, uid=0, gid=0, mode=0o700)
    _dir(svc / "certs", uid=0, gid=0, mode=0o700)
    _dir(svc / "certs" / "CAs", uid=0, gid=0, mode=0o700)
    _write(svc / "certs" / "public.crt", leaves["minio"][0], uid=0, gid=0, mode=0o644)
    _write(svc / "certs" / "private.key", leaves["minio"][1], uid=0, gid=0, mode=0o600)
    _write(svc / "certs" / "CAs" / "ca.crt", ca_pem, uid=0, gid=0, mode=0o644)
    _write(svc / "access_key", s3_access, uid=0, gid=0, mode=0o600)
    _write(svc / "secret_key", s3_secret, uid=0, gid=0, mode=0o600)

    svc = root / "mailpit"
    _dir(svc, uid=0, gid=0, mode=0o700)
    _write(svc / "server.crt", leaves["mailpit"][0], uid=0, gid=0, mode=0o644)
    _write(svc / "server.key", leaves["mailpit"][1], uid=0, gid=0, mode=0o600)

    bot_secret = _secret()
    app = root / "app"
    _dir(app, uid=app_uid, gid=app_gid, mode=0o700)
    for name, value in {
        "postgres_password": pg_password,
        "redis_password": redis_password,
        "rabbitmq_password": amqp_password,
        "s3_access_key": s3_access,
        "s3_secret_key": s3_secret,
        "jwt_signing_key": _secret(),
        "token_hash_pepper": _secret(),
        "field_encryption_key": Fernet.generate_key().decode("ascii"),
        "discord_bot_service_secret": bot_secret,
    }.items():
        _write(app / name, value, uid=app_uid, gid=app_gid, mode=0o600)

    bot = root / "bot"
    _dir(bot, uid=app_uid, gid=app_gid, mode=0o700)
    _write(bot / "service_secret", bot_secret, uid=app_uid, gid=app_gid, mode=0o600)

    _dir(root / "public", uid=app_uid, gid=app_gid, mode=0o755)
    _write(root / MARKER, "ok\n", uid=0, gid=0, mode=0o644)


def main() -> int:
    if (ROOT / MARKER).exists():
        print("pilot-init: certificates and secrets already exist; nothing changed.")
        return 0
    if any(ROOT.iterdir()) if ROOT.exists() else False:
        print(
            "pilot-init: the secrets volume is partly filled (an earlier run stopped "
            "half-way). Remove the pilot volumes as the guide explains, then start again.",
            file=sys.stderr,
        )
        return 1
    initialise(ROOT)
    print("pilot-init: created a local CA, TLS certificates and random secrets.")
    print("pilot-init: no secret was printed; they stay inside the pilot_secrets volume.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
