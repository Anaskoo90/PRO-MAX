"""Organization registration is limited per client IP and per owner email (PostgreSQL +
Redis, through the real app).

Every attempt counts, before validation or any database work, so these tests use attempts
that would otherwise fail validation: they never need the global system roles seeded."""

# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import random
import uuid

import httpx
import pytest
from app.main import app
from sqlalchemy import text

from tests.http_harness import API, http_env  # noqa: F401  (fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

LIMITED = 403


def client_from_new_ip() -> httpx.AsyncClient:
    ip = f"192.168.{random.randint(1, 250)}.{random.randint(1, 250)}"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(ip, 5555)), base_url="http://testserver"
    )


def body(email: str, slug: str | None = None, password: str = "weak") -> dict:
    return {
        "org_name": "Limit test",
        "slug": slug or f"lim-{uuid.uuid4().hex[:8]}",
        "owner_email": email,
        "owner_password": password,
        "owner_display_name": "Owner",
    }


async def org_count(env) -> int:
    async with env.make_uow() as uow:
        return (
            await uow.session.execute(text("SELECT count(*) FROM identity.organizations"))
        ).scalar()


async def test_the_sixth_attempt_from_one_ip_is_refused_before_anything_is_written(
    http_env,
) -> None:
    before = await org_count(http_env)
    codes = []
    for _ in range(6):
        email = f"ip-{uuid.uuid4().hex[:8]}@example.com"  # new email each time: only the IP repeats
        r = await http_env.client.post(f"{API}/organizations/register", json=body(email))
        codes.append(r.status_code)
    assert codes[:5] == [422] * 5  # weak password: validation ran
    assert codes[5] == LIMITED  # refused before validation
    assert await org_count(http_env) == before


async def test_the_fourth_attempt_with_one_email_is_refused_from_any_ip(http_env) -> None:
    email = f"same-{uuid.uuid4().hex[:8]}@example.com"
    codes = []
    for _ in range(4):
        async with client_from_new_ip() as client:
            codes.append(
                (await client.post(f"{API}/organizations/register", json=body(email))).status_code
            )
    assert codes == [422, 422, 422, LIMITED]
    async with client_from_new_ip() as client:  # the same email in another case
        upper = await client.post(f"{API}/organizations/register", json=body(email.upper()))
    assert upper.status_code == LIMITED


async def test_the_refusal_is_the_same_for_taken_and_free_slugs(http_env) -> None:
    taken = await http_env.create_tenant("lim-taken")
    for _ in range(5):
        await http_env.client.post(
            f"{API}/organizations/register", json=body(f"x-{uuid.uuid4().hex[:6]}@example.com")
        )
    a = await http_env.client.post(
        f"{API}/organizations/register",
        json=body("a@example.com", slug=taken.slug, password="Strong-Passphrase-123!"),
    )
    b = await http_env.client.post(
        f"{API}/organizations/register",
        json=body(
            "b@example.com", slug=f"free-{uuid.uuid4().hex[:6]}", password="Strong-Passphrase-123!"
        ),
    )
    assert (a.status_code, a.json()["message"]) == (b.status_code, b.json()["message"])
    assert a.status_code == LIMITED


async def test_other_ips_and_emails_are_unaffected(http_env) -> None:
    for _ in range(6):
        await http_env.client.post(
            f"{API}/organizations/register", json=body(f"y-{uuid.uuid4().hex[:6]}@example.com")
        )
    async with client_from_new_ip() as other:
        r = await other.post(
            f"{API}/organizations/register", json=body(f"z-{uuid.uuid4().hex[:6]}@example.com")
        )
    assert r.status_code == 422  # reached validation: not limited
