"""Check that the running pilot is wired the way its guide promises.

Run inside the api container through app-env.sh (pilot.sh check / pilot.ps1 check, and CI).
Prints one PASS/FAIL line per check and never a secret, URL credential or key.
Exit code 0 only if every check passes.
"""

from __future__ import annotations

import asyncio
import os
import smtplib
import socket
import ssl
import urllib.error
import urllib.request
import uuid
from email.message import EmailMessage
from urllib.parse import urlsplit

RESULTS: list[tuple[str, bool]] = []


def record(name: str, ok: bool) -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}", flush=True)


def _status(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str]]:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return response.status, dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers)


def _refused(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=3):
            return False
    except OSError:
        return True


def check_api_and_web() -> None:
    status, _ = _status("http://127.0.0.1:8000/health/ready")
    record("API ready (database, Redis, RabbitMQ reachable over TLS)", status == 200)
    try:
        status, headers = _status("http://web:8080/")
        record("web app served by nginx", status == 200)
        record(
            "web sends a Content-Security-Policy",
            any(k.lower() == "content-security-policy" for k in headers),
        )
        status, _ = _status("http://web:8080/api/v1/users/me")
        record("web forwards /api/ to the API (401 without a session)", status == 401)
    except OSError:
        record("web app served by nginx", False)


async def check_postgres() -> None:
    import asyncpg

    url = urlsplit(os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql", 1))
    params = dict(
        host=url.hostname,
        port=url.port or 5432,
        user=url.username,
        password=url.password,
        database=url.path.lstrip("/"),
    )
    context = ssl.create_default_context(cafile=os.environ["PGSSLROOTCERT"])
    try:
        connection = await asyncpg.connect(**params, ssl=context, timeout=10)
        tls = await connection.fetchval("select ssl from pg_stat_ssl where pid = pg_backend_pid()")
        await connection.close()
        record("PostgreSQL: TLS with certificate and host name check", tls is True)
    except Exception:  # noqa: BLE001 - only the outcome is reported
        record("PostgreSQL: TLS with certificate and host name check", False)
    try:
        connection = await asyncpg.connect(**params, ssl=False, timeout=10)
        await connection.close()
        record("PostgreSQL: plain-text login refused", False)
    except Exception:  # noqa: BLE001
        record("PostgreSQL: plain-text login refused", True)


async def check_redis() -> None:
    from redis.asyncio import Redis

    client = Redis.from_url(os.environ["REDIS_URL"])
    try:
        record("Redis: TLS with certificate check", bool(await client.ping()))
    except Exception:  # noqa: BLE001
        record("Redis: TLS with certificate check", False)
    finally:
        await client.aclose()
    try:
        with socket.create_connection(("redis", 6379), timeout=3) as raw:
            raw.sendall(b"PING\r\n")
            raw.settimeout(3)
            reply = raw.recv(16)
        record("Redis: plain-text commands refused", not reply.startswith(b"+PONG"))
    except OSError:
        record("Redis: plain-text commands refused", True)


async def check_rabbitmq() -> None:
    import aio_pika

    try:
        connection = await aio_pika.connect(os.environ["RABBITMQ_URL"], timeout=10)
        await connection.close()
        record("RabbitMQ: AMQPS with certificate check", True)
    except Exception:  # noqa: BLE001
        record("RabbitMQ: AMQPS with certificate check", False)
    record("RabbitMQ: plain-text port 5672 closed", _refused("rabbitmq", 5672))


async def check_storage() -> None:
    import aioboto3

    key = f"pilot-selfcheck/{uuid.uuid4().hex}"
    session = aioboto3.Session()
    try:
        async with session.client(
            "s3",
            endpoint_url=os.environ["S3_ENDPOINT_URL"],
            region_name=os.environ.get("S3_REGION", "us-east-1"),
            aws_access_key_id=os.environ["S3_ACCESS_KEY"],
            aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        ) as client:
            bucket = os.environ["S3_BUCKET"]
            await client.put_object(Bucket=bucket, Key=key, Body=b"ok")
            body = await (await client.get_object(Bucket=bucket, Key=key))["Body"].read()
            await client.delete_object(Bucket=bucket, Key=key)
        record("MinIO: HTTPS upload and download", body == b"ok")
    except Exception:  # noqa: BLE001
        record("MinIO: HTTPS upload and download", False)


def check_smtp() -> None:
    host, port = os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "1025"))
    message = EmailMessage()
    message["From"] = "selfcheck@guilddesk.pilot"
    message["To"] = "owner@guilddesk.pilot"
    message["Subject"] = "GuildDesk pilot self-check"
    message.set_content("The pilot can send email over STARTTLS.")
    try:
        with smtplib.SMTP(host, port, timeout=10) as client:
            client.starttls(context=ssl.create_default_context())
            client.send_message(message)
        record("Mailpit: email over STARTTLS with certificate check", True)
    except Exception:  # noqa: BLE001
        record("Mailpit: email over STARTTLS with certificate check", False)
    try:
        with smtplib.SMTP(host, port, timeout=10) as client:
            client.send_message(message)
        record("Mailpit: email without STARTTLS refused", False)
    except smtplib.SMTPException:
        record("Mailpit: email without STARTTLS refused", True)
    except OSError:
        record("Mailpit: email without STARTTLS refused", False)


async def main() -> int:
    check_api_and_web()
    await check_postgres()
    await check_redis()
    await check_rabbitmq()
    await check_storage()
    check_smtp()
    failed = [name for name, ok in RESULTS if not ok]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
