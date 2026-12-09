"""Account-security and team changes reach the organization's audit log (PostgreSQL +
Redis, through the real app), written in the same transaction as the change.

Entries are read through the query service behind GET /organizations/{id}/audit-logs.
"""

# ruff: noqa: F811  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import json
import uuid

import pytest
from app.identity.domain.entities import User
from app.identity.domain.exceptions import UserNotFoundError
from app.identity.domain.organization import Organization
from app.identity.domain.team import TeamRole
from app.identity.domain.value_objects import Email
from app.main import identity_module
from app.platform_core.security.hashing import PasswordHashingService
from app.platform_core.shared_kernel.types import OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7

from tests.http_harness import API, PASSWORD, http_env  # noqa: F401  (fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NEW_PASSWORD = "Audited-Passphrase-For-Tests-58!"


class CapturedMail:
    def __init__(self) -> None:
        self.sent: list = []

    async def dispatch(self, request) -> None:
        self.sent.append(request)

    def token(self, subject: str) -> str:
        message = [m for m in self.sent if m.subject == subject][-1]
        return message.body.split("token=", 1)[1].split()[0].strip()


@pytest.fixture
def mail(monkeypatch) -> CapturedMail:
    captured = CapturedMail()
    for service in (
        identity_module.email_verification_service,
        identity_module.password_management_service,
        identity_module.email_change_service,
    ):
        monkeypatch.setattr(service, "_notification_dispatcher", captured)
    return captured


async def entries(org_id, **filters) -> list:
    return await identity_module.audit_log_query_service.list_for_org(
        org_id=org_id, category=filters.get("category"), source=None, limit=200
    )


def actions(records) -> list[str]:
    return [r.action for r in records]


def no_secrets(records, *secrets_: str) -> None:
    blob = json.dumps([r.metadata for r in records], default=str)
    for secret in secrets_:
        assert secret not in blob
    assert "token" not in blob.lower() and "hash" not in blob.lower()


async def test_sign_in_sign_out_and_session_events(http_env) -> None:
    owner = await http_env.create_tenant("aud-auth")
    bad = await http_env.login(owner, password="Wrong-Password-1A!")
    assert bad.status_code == 422
    first = await http_env.login_ok(owner)
    second = await http_env.login_ok(owner)

    sessions = await http_env.client.get(f"{API}/auth/sessions", headers=http_env.bearer(second))
    other = [s for s in sessions.json()["data"] if not s.get("is_current")][0]
    revoke = await http_env.client.delete(
        f"{API}/auth/sessions/{other['id']}", headers=http_env.bearer(second)
    )
    assert revoke.status_code in (200, 204)
    out = await http_env.client.post(
        f"{API}/auth/logout",
        json={"refresh_token": second["refresh_token"]},
        headers=http_env.bearer(second),
    )
    assert out.status_code in (200, 204)

    records = await entries(owner.org_id)
    got = actions(records)
    assert got.count("login_failed") == 1
    assert got.count("login_succeeded") == 2
    assert "session_revoked" in got and "logout" in got
    failed = next(r for r in records if r.action == "login_failed")
    assert failed.actor_user_id is None and failed.metadata == {"reason": "invalid_password"}
    no_secrets(records, PASSWORD, first["refresh_token"], second["refresh_token"])


async def test_unknown_email_writes_nothing(http_env) -> None:
    owner = await http_env.create_tenant("aud-ghost")
    before = len(await entries(owner.org_id))
    ghost = await http_env.client.post(
        f"{API}/auth/login",
        json={"org_slug": owner.slug, "email": "ghost@example.com", "password": "x" * 12},
    )
    assert ghost.status_code == 422
    assert len(await entries(owner.org_id)) == before


async def test_password_change_and_failed_attempt(http_env) -> None:
    owner = await http_env.create_tenant("aud-pw")
    tokens = await http_env.login_ok(owner)
    wrong = await http_env.client.post(
        f"{API}/users/me/password/change",
        json={"current_password": "Not-The-Password-1!", "new_password": NEW_PASSWORD},
        headers=http_env.bearer(tokens),
    )
    assert wrong.status_code == 422
    assert "password_changed" not in actions(await entries(owner.org_id))
    ok = await http_env.client.post(
        f"{API}/users/me/password/change",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=http_env.bearer(tokens),
    )
    assert ok.status_code == 204
    records = await entries(owner.org_id)
    assert actions(records).count("password_changed") == 1
    no_secrets(records, PASSWORD, NEW_PASSWORD)


async def test_password_reset_events(http_env, mail) -> None:
    owner = await http_env.create_tenant("aud-reset")
    await http_env.client.post(
        f"{API}/auth/password/forgot", json={"org_slug": owner.slug, "email": owner.email}
    )
    token = mail.token("Reset your GuildDesk password")
    reset = await http_env.client.post(
        f"{API}/auth/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
    )
    assert reset.status_code == 204
    records = await entries(owner.org_id)
    assert {"password_reset_requested", "password_reset_completed"} <= set(actions(records))
    no_secrets(records, token, NEW_PASSWORD)


async def test_verification_events(http_env, mail) -> None:
    slug = f"aud-ver-{uuid.uuid4().hex[:8]}"
    email = f"{slug}@example.com"
    org = Organization.create(name="Audit verify", slug=slug, owner_user_id=UserId(new_uuid7()))
    owner = User.register(
        org_id=OrgId(org.id),
        email=Email(email),
        password_hash=PasswordHashingService().hash(PASSWORD),
        display_name="Owner",
    )
    org.owner_user_id = UserId(owner.id)
    async with http_env.make_uow() as uow:
        await uow.organizations.add(org)
        await uow.flush()
        await uow.users.add(owner)
        await uow.commit()
    http_env.org_ids.append(org.id)

    await http_env.client.post(
        f"{API}/auth/email/resend-verification", json={"org_slug": slug, "email": email}
    )
    token = mail.token("Verify your GuildDesk email address")
    assert (
        await http_env.client.post(f"{API}/users/me/email/verify", json={"token": token})
    ).status_code == 204
    records = await entries(OrgId(org.id))
    assert {"email_verification_sent", "email_verified"} <= set(actions(records))
    no_secrets(records, token)


async def test_email_change_and_username_events_mask_addresses(http_env, mail) -> None:
    owner = await http_env.create_tenant("aud-email")
    tokens = await http_env.login_ok(owner)
    new_email = f"moved-{uuid.uuid4().hex[:6]}@example.org"
    await http_env.client.post(
        f"{API}/users/me/email/change",
        json={"new_email": new_email, "current_password": PASSWORD},
        headers=http_env.bearer(tokens),
    )
    token = mail.token("Confirm your new GuildDesk email address")
    confirmed = await http_env.client.post(
        f"{API}/users/me/email/change/confirm",
        json={"token": token},
        headers=http_env.bearer(tokens),
    )
    assert confirmed.status_code == 200
    fresh = (
        await http_env.client.post(
            f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
    ).json().get("data") or tokens
    renamed = await http_env.client.put(
        f"{API}/users/me/username",
        json={"username": "audited.user"},
        headers=http_env.bearer(fresh),
    )
    assert renamed.status_code == 200

    records = await entries(owner.org_id)
    changed = next(r for r in records if r.action == "email_changed")
    assert changed.metadata["new_email"] == "m***@example.org"
    assert changed.metadata["old_email"].endswith("***@example.com")
    assert "email_change_requested" in actions(records)
    username = next(r for r in records if r.action == "username_changed")
    assert username.metadata == {"old_username": None, "new_username": "audited.user"}
    no_secrets(records, token, owner.email, new_email)


async def test_team_events_carry_the_actor(http_env) -> None:
    owner = await http_env.create_tenant("aud-team")
    member = await http_env.create_tenant("aud-team-m")  # a user in another org: refused below
    teams = identity_module.team_service
    actor = UserId(owner.user.id)
    team = await teams.create_team(org_id=owner.org_id, name="Core", actor_user_id=actor)
    parent = await teams.create_team(org_id=owner.org_id, name="Parent", actor_user_id=actor)
    await teams.update_team(
        org_id=owner.org_id, team_id=team.id, name="Core 2", description=None, actor_user_id=actor
    )
    await teams.set_parent(
        org_id=owner.org_id, team_id=team.id, parent_team_id=parent.id, actor_user_id=actor
    )
    await teams.add_member(org_id=owner.org_id, team_id=team.id, user_id=actor, actor_user_id=actor)
    await teams.update_member_role(
        org_id=owner.org_id,
        team_id=team.id,
        user_id=actor,
        team_role=TeamRole.LEAD,
        actor_user_id=actor,
    )
    await teams.remove_member(
        org_id=owner.org_id, team_id=team.id, user_id=actor, actor_user_id=actor
    )
    with pytest.raises(UserNotFoundError):  # a user of another organization
        await teams.add_member(
            org_id=owner.org_id,
            team_id=team.id,
            user_id=UserId(member.user.id),
            actor_user_id=actor,
        )
    await teams.delete_team(org_id=owner.org_id, team_id=team.id, actor_user_id=actor)

    records = await entries(owner.org_id, category="team_change")
    assert sorted(actions(records)) == sorted(
        [
            "team_created",
            "team_created",
            "team_updated",
            "team_parent_changed",
            "team_member_added",
            "team_member_role_changed",
            "team_member_removed",
            "team_deleted",
        ]
    )
    assert all(r.actor_user_id == owner.user.id for r in records)
    role = next(r for r in records if r.action == "team_member_role_changed")
    assert role.metadata["from"] == "member" and role.metadata["to"] == "lead"
    assert await entries(member.org_id, category="team_change") == []  # isolated per org
