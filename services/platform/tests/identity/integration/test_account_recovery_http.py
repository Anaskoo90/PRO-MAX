"""Signing in for the first time, or again, without help: the public recovery endpoints
through the real app (PostgreSQL + Redis).

The dead end this suite pins down: a newly registered owner is `pending_verification`,
login refuses that status, and the only resend endpoint needed a login - so an owner whose
verification email was lost could never get in. Password reset needed the organization's
internal id, which nobody signing in knows.
"""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import uuid

import httpx
import pytest
from app.identity.domain.entities import User, UserStatus
from app.identity.domain.organization import Organization
from app.identity.domain.value_objects import Email
from app.main import app, identity_module
from app.platform_core.api.cors import cors_middleware_options
from app.platform_core.configuration.profiles import EnvironmentProfile
from app.platform_core.security.hashing import PasswordHashingService
from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7
from sqlalchemy import text
from starlette.middleware.cors import CORSMiddleware

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NEW_PASSWORD = "Recovered-Passphrase-For-Tests-47!"


class CapturedMail:
    def __init__(self) -> None:
        self.sent: list = []

    async def dispatch(self, request) -> None:
        self.sent.append(request)

    def to(self, address: str, subject: str) -> list:
        return [m for m in self.sent if m.recipient == address and m.subject == subject]

    def token(self, address: str, subject: str) -> str:
        message = self.to(address, subject)[-1]
        return message.body.split("token=", 1)[1].strip()


VERIFY = "Verify your GuildDesk email address"
RESET = "Reset your GuildDesk password"


@pytest.fixture
def mail(monkeypatch) -> CapturedMail:
    captured = CapturedMail()
    monkeypatch.setattr(identity_module.email_verification_service, "_notification_dispatcher", captured)
    monkeypatch.setattr(identity_module.password_management_service, "_notification_dispatcher", captured)
    return captured


async def register(env, email: str, tag: str = "rec") -> str:
    """An organization whose owner has just signed up: status pending_verification, exactly
    as organization registration leaves it (created directly, so this suite does not seed
    the global system roles other suites expect to be absent)."""
    slug = f"{tag}-{uuid.uuid4().hex[:8]}"
    org = Organization.create(name=f"{tag} org", slug=slug, owner_user_id=UserId(new_uuid7()))
    owner = User.register(
        org_id=OrgId(org.id), email=Email(email),
        password_hash=PasswordHashingService().hash(PASSWORD), display_name="Owner",
    )
    org.owner_user_id = UserId(owner.id)
    async with env.make_uow() as uow:
        await uow.organizations.add(org)
        await uow.flush()
        await uow.users.add(owner)
        await uow.commit()
    env.org_ids.append(org.id)
    assert owner.status == UserStatus.PENDING_VERIFICATION
    return slug


async def login(env, slug: str, email: str, password: str = PASSWORD):
    return await env.client.post(f"{API}/auth/login", json={"org_slug": slug, "email": email, "password": password})


async def resend(env, slug: str, email: str):
    return await env.client.post(f"{API}/auth/email/resend-verification", json={"org_slug": slug, "email": email})


def fresh_email(tag: str = "owner") -> str:
    return f"{tag}-{uuid.uuid4().hex[:8]}@example.com"


# --- verification without a login -------------------------------------------------------


async def test_unverified_owner_whose_email_was_lost_can_verify_and_sign_in(http_env, mail) -> None:
    email = fresh_email()
    slug = await register(http_env, email)
    refused = await login(http_env, slug, email)
    assert refused.status_code == 422
    assert "pending_verification" in refused.json()["message"]

    # Its registration email is lost: nothing in the mailbox.
    assert (await resend(http_env, slug, email)).status_code == 204
    token = mail.token(email, VERIFY)

    verified = await http_env.client.post(f"{API}/users/me/email/verify", json={"token": token})
    assert verified.status_code == 204
    assert (await login(http_env, slug, email)).status_code == 200


async def test_resend_link_supersedes_the_older_one(http_env, mail) -> None:
    email = fresh_email()
    slug = await register(http_env, email)
    await resend(http_env, slug, email)
    first = mail.token(email, VERIFY)
    await resend(http_env, slug, email)
    second = mail.token(email, VERIFY)
    assert first != second
    old = await http_env.client.post(f"{API}/users/me/email/verify", json={"token": first})
    assert old.status_code in (409, 410, 422)
    assert (await http_env.client.post(f"{API}/users/me/email/verify", json={"token": second})).status_code == 204


async def test_resend_reveals_nothing_and_sends_nothing_for_other_cases(http_env, mail) -> None:
    tenant = await http_env.create_tenant("rec-active")  # verified, active owner
    cases = [
        (tenant.slug, tenant.email),                  # already verified
        (tenant.slug, fresh_email("nobody")),         # no such account
        (f"no-org-{uuid.uuid4().hex[:8]}", tenant.email),  # no such organization
    ]
    for slug, email in cases:
        response = await resend(http_env, slug, email)
        assert response.status_code == 204
        assert response.content == b""
    assert mail.sent == []


async def test_resend_is_scoped_to_the_named_organization(http_env, mail) -> None:
    email = fresh_email("same")
    slug_a = await register(http_env, email, "rec-a")
    slug_b = await register(http_env, email, "rec-b")

    await resend(http_env, slug_a, email)
    assert len(mail.to(email, VERIFY)) == 1
    token = mail.token(email, VERIFY)
    assert (await http_env.client.post(f"{API}/users/me/email/verify", json={"token": token})).status_code == 204

    assert (await login(http_env, slug_a, email)).status_code == 200
    assert (await login(http_env, slug_b, email)).status_code == 422  # untouched


async def test_resend_is_rate_limited_the_same_way_for_real_and_unknown_accounts(http_env, mail) -> None:
    email = fresh_email()
    slug = await register(http_env, email)
    ghost_slug, ghost_email = f"ghost-{uuid.uuid4().hex[:8]}", fresh_email("ghost")
    for target_slug, target_email in ((slug, email), (ghost_slug, ghost_email)):
        codes = [(await resend(http_env, target_slug, target_email)).status_code for _ in range(6)]
        assert codes == [204] * 5 + [403], (target_slug, codes)


async def test_resend_validates_input(http_env, mail) -> None:
    bad = await http_env.client.post(f"{API}/auth/email/resend-verification", json={"org_slug": "x", "email": "nope"})
    assert bad.status_code == 422
    assert mail.sent == []


# --- password reset by organization slug ---------------------------------------------------


async def test_password_reset_by_slug_from_the_sign_in_page(http_env, mail) -> None:
    tenant = await http_env.create_tenant("rec-pw")
    other_session = await http_env.login_ok(tenant)

    forgot = await http_env.client.post(f"{API}/auth/password/forgot", json={"org_slug": tenant.slug, "email": tenant.email})
    assert forgot.status_code == 204
    token = mail.token(tenant.email, RESET)
    reset = await http_env.client.post(f"{API}/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD})
    assert reset.status_code == 204

    refused = await login(http_env, tenant.slug, tenant.email)
    assert refused.status_code == 422 and refused.json()["message"] == "Email or password is incorrect"
    assert (await login(http_env, tenant.slug, tenant.email, NEW_PASSWORD)).status_code == 200
    old = await http_env.client.post(f"{API}/auth/refresh", json={"refresh_token": other_session["refresh_token"]})
    assert old.status_code in (401, 404)  # the old session is gone
    again = await http_env.client.post(f"{API}/auth/password/reset", json={"token": token, "new_password": "Another-Passphrase-99!"})
    assert again.status_code in (409, 410, 422)


async def test_password_reset_by_id_still_works(http_env, mail) -> None:
    tenant = await http_env.create_tenant("rec-pwid")
    forgot = await http_env.client.post(f"{API}/auth/password/forgot", json={"org_id": str(tenant.org_id), "email": tenant.email})
    assert forgot.status_code == 204
    assert len(mail.to(tenant.email, RESET)) == 1


async def test_password_reset_unknown_slug_or_email_reveals_nothing(http_env, mail) -> None:
    tenant = await http_env.create_tenant("rec-pwx")
    for body in (
        {"org_slug": f"no-org-{uuid.uuid4().hex[:8]}", "email": tenant.email},
        {"org_slug": tenant.slug, "email": fresh_email("nobody")},
    ):
        response = await http_env.client.post(f"{API}/auth/password/forgot", json=body)
        assert response.status_code == 204
        assert response.content == b""
    assert mail.sent == []


@pytest.mark.parametrize("body", [
    {"email": "a@example.com"},
    {"email": "a@example.com", "org_slug": "x", "org_id": "01a25af4-453a-7b3c-9417-26c40396fc0d"},
])
async def test_password_reset_needs_exactly_one_organization(http_env, mail, body) -> None:
    assert (await http_env.client.post(f"{API}/auth/password/forgot", json=body)).status_code == 422
    assert mail.sent == []


async def test_password_reset_for_one_organization_leaves_the_other_alone(http_env, mail) -> None:
    email = fresh_email("same-pw")
    slug_a = await register(http_env, email, "rec-pa")
    slug_b = await register(http_env, email, "rec-pb")
    await http_env.client.post(f"{API}/auth/password/forgot", json={"org_slug": slug_a, "email": email})
    assert len(mail.to(email, RESET)) == 1
    token = mail.token(email, RESET)
    assert (await http_env.client.post(f"{API}/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD})).status_code == 204
    for slug in (slug_a, slug_b):  # both still unverified; B keeps its original password
        await resend(http_env, slug, email)
        t = mail.token(email, VERIFY)
        await http_env.client.post(f"{API}/users/me/email/verify", json={"token": t})
    assert (await login(http_env, slug_a, email, NEW_PASSWORD)).status_code == 200
    assert (await login(http_env, slug_b, email, NEW_PASSWORD)).json()["message"] == "Email or password is incorrect"
    assert (await login(http_env, slug_b, email, PASSWORD)).status_code == 200


async def test_password_reset_requests_are_rate_limited(http_env, mail) -> None:
    tenant = await http_env.create_tenant("rec-pwl")
    codes = [
        (await http_env.client.post(f"{API}/auth/password/forgot", json={"org_slug": tenant.slug, "email": tenant.email})).status_code
        for _ in range(6)
    ]
    assert codes == [204] * 5 + [403]


# --- forgot organization -------------------------------------------------------------------

FIND = "Your GuildDesk organizations"


async def find(env, email: str):
    return await env.client.post(f"{API}/auth/organizations/find", json={"email": email})


async def test_forgot_organization_emails_every_organization_of_that_address_only(http_env, mail) -> None:
    email = fresh_email("multi")
    slug_a = await register(http_env, email, "fo-a")
    slug_b = await register(http_env, email, "fo-b")
    stranger = await http_env.create_tenant("fo-other")  # a different address, other organization

    response = await find(http_env, email.upper())  # case-insensitive
    assert response.status_code == 204 and response.content == b""
    (message,) = mail.to(email, FIND)
    assert f'"{slug_a}"' in message.body and f'"{slug_b}"' in message.body
    assert "email not verified yet" in message.body
    assert stranger.slug not in message.body
    assert all(m.recipient == email for m in mail.sent)  # nobody else is told anything


async def test_forgot_organization_reveals_nothing_for_unknown_addresses(http_env, mail) -> None:
    known = await http_env.create_tenant("fo-known")
    real = await find(http_env, known.email)
    ghost = await find(http_env, fresh_email("ghost"))
    assert (real.status_code, real.content) == (ghost.status_code, ghost.content) == (204, b"")
    assert len(mail.sent) == 1 and mail.sent[0].recipient == known.email


async def test_forgot_organization_is_rate_limited_the_same_way_for_unknown_addresses(http_env, mail) -> None:
    known = await http_env.create_tenant("fo-rl")
    for email in (known.email, fresh_email("ghost")):
        codes = [(await find(http_env, email)).status_code for _ in range(6)]
        assert codes == [204] * 5 + [403], codes


# --- more reset cases -------------------------------------------------------------------------


async def test_expired_reset_link_is_refused(http_env, mail) -> None:
    tenant = await http_env.create_tenant("rec-exp")
    await http_env.client.post(f"{API}/auth/password/forgot", json={"org_slug": tenant.slug, "email": tenant.email})
    token = mail.token(tenant.email, RESET)
    async with http_env.make_uow() as uow:
        await uow.session.execute(
            text("UPDATE identity.password_reset_tokens SET expires_at = now() - interval '1 minute' "
                 "WHERE user_id = :u"),
            {"u": tenant.user.id},
        )
        await uow.commit()
    refused = await http_env.client.post(f"{API}/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD})
    assert refused.status_code in (409, 410, 422)
    assert "expired" in refused.json()["message"].lower()
    assert (await login(http_env, tenant.slug, tenant.email)).status_code == 200  # old password still works


async def test_reset_of_an_unverified_account_still_requires_verification(http_env, mail) -> None:
    email = fresh_email("unverified")
    slug = await register(http_env, email, "rec-unv")
    await http_env.client.post(f"{API}/auth/password/forgot", json={"org_slug": slug, "email": email})
    reset = await http_env.client.post(
        f"{API}/auth/password/reset", json={"token": mail.token(email, RESET), "new_password": NEW_PASSWORD}
    )
    assert reset.status_code == 204
    still = await login(http_env, slug, email, NEW_PASSWORD)
    assert still.status_code == 422 and "pending_verification" in still.json()["message"]
    await resend(http_env, slug, email)
    await http_env.client.post(f"{API}/users/me/email/verify", json={"token": mail.token(email, VERIFY)})
    assert (await login(http_env, slug, email, NEW_PASSWORD)).status_code == 200


async def test_reset_with_another_organizations_slug_sends_nothing(http_env, mail) -> None:
    mine = await http_env.create_tenant("rec-mine")
    other = await http_env.create_tenant("rec-theirs")
    response = await http_env.client.post(
        f"{API}/auth/password/forgot", json={"org_slug": other.slug, "email": mine.email}
    )
    assert response.status_code == 204 and response.content == b""
    assert mail.sent == []


@pytest.mark.parametrize("path", ["/auth/password/forgot", "/auth/email/resend-verification", "/auth/organizations/find"])
async def test_recovery_endpoints_refuse_a_foreign_sites_preflight(path) -> None:
    options = cors_middleware_options(configured=["http://localhost:5173"], environment=EnvironmentProfile.LOCAL)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=CORSMiddleware(app, **options)), base_url="http://localhost:8000"
    ) as client:
        evil = await client.options(f"{API}{path}", headers={
            "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type"})
        ours = await client.options(f"{API}{path}", headers={
            "Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type"})
    assert evil.status_code == 400
    assert ours.status_code == 200
