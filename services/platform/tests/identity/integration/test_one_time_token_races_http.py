"""C11: one-time tokens are consumed atomically (real PostgreSQL, independent transactions).

Interleaving that defeated the read-check-write consumption: request B reads the token
(still unused) and pauses; request A consumes the token and commits; B resumes. With the
old code B then acted on its stale read and succeeded too. With atomic consumption
(`UPDATE ... WHERE consumed_at IS NULL AND expires_at > now() RETURNING`), B's claim
matches nothing and B is refused, changing nothing.
"""

# ruff: noqa: F811, E501  -- `http_env` is a fixture imported from tests.http_harness.

from __future__ import annotations

import asyncio
import secrets
import uuid

import pytest
from app.discord_integration.domain.entities import GuildSetupToken
from app.discord_integration.domain.exceptions import SetupCodeAlreadyUsedError
from app.discord_integration.infrastructure.repositories import SqlAlchemyGuildSetupTokenRepository
from app.identity.domain.entities import EmailVerificationToken, PasswordResetToken
from app.identity.domain.exceptions import TokenAlreadyUsedError, TokenExpiredError
from app.identity.domain.invitation import OrganizationInvitation
from app.identity.domain.rbac import Role
from app.identity.domain.value_objects import Email
from app.identity.infrastructure.invitation_repository import (
    SqlAlchemyOrganizationInvitationRepository,
)
from app.identity.infrastructure.repositories import (
    SqlAlchemyEmailVerificationTokenRepository,
    SqlAlchemyPasswordResetTokenRepository,
)
from app.identity.infrastructure.unit_of_work import IdentityUnitOfWork
from app.main import discord_integration_module, identity_module
from app.platform_core.security.hashing import hash_for_lookup
from app.platform_core.shared_kernel.types import OrgId
from sqlalchemy import text

from tests.http_harness import http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

GATE_TIMEOUT = 10
NEW_PASSWORD = "Another-Strong-Passphrase-42!"


class PauseFirstCall:
    """Pauses the first call of a wrapped coroutine (after it ran) until released."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.release = asyncio.Event()

    def wrap(self, original):
        gate = self

        async def wrapper(*args, **kwargs):
            result = await original(*args, **kwargs)
            if not gate.reached.is_set():
                gate.reached.set()
                await asyncio.wait_for(gate.release.wait(), GATE_TIMEOUT)
            return result

        return wrapper


async def _stale_read_race(monkeypatch, repository_class, first, second):
    """B (`second`) reads the token and pauses; A (`first`) runs to completion; B resumes."""
    gate = PauseFirstCall()
    monkeypatch.setattr(
        repository_class, "get_by_token_hash", gate.wrap(repository_class.get_by_token_hash)
    )
    b = asyncio.create_task(second())
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    a_result = await asyncio.wait_for(first(), 30)
    gate.release.set()
    b_result = await asyncio.wait_for(asyncio.gather(b, return_exceptions=True), 30)
    return a_result, b_result[0]


async def _scalar(sql: str, **params):
    async with identity_module._uow_factory() as uow:
        return (await uow.session.execute(text(sql), params)).scalar_one()


# --- password reset ---------------------------------------------------------------------------


async def _reset_token(user_id, **overrides) -> str:
    raw = secrets.token_urlsafe(32)
    token = PasswordResetToken.create(
        user_id=user_id,
        token_hash=hash_for_lookup(
            raw, secret_pepper=identity_module.password_management_service._token_pepper
        ),
    )
    for name, value in overrides.items():
        setattr(token, name, value)
    async with identity_module._uow_factory() as uow:
        await uow.password_reset_tokens.add(token)
        await uow.commit()
    return raw


async def test_a_password_reset_token_cannot_be_used_twice_concurrently(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("reset-twice")
    raw = await _reset_token(tenant.user.id)
    service = identity_module.password_management_service

    _, second = await _stale_read_race(
        monkeypatch,
        SqlAlchemyPasswordResetTokenRepository,
        lambda: service.reset_password(raw_token=raw, new_password=NEW_PASSWORD),
        lambda: service.reset_password(raw_token=raw, new_password="Attacker-Chosen-Pass-77!"),
    )

    assert isinstance(second, TokenAlreadyUsedError), second
    # The password that stands is the first request's.
    assert (await http_env.login(tenant, password=NEW_PASSWORD)).status_code == 200


async def test_an_expired_password_reset_token_is_refused(http_env) -> None:
    from app.platform_core.shared_kernel.utils import utcnow

    tenant = await http_env.create_tenant("reset-expired")
    raw = await _reset_token(tenant.user.id, expires_at=utcnow())
    with pytest.raises(TokenExpiredError):
        await identity_module.password_management_service.reset_password(
            raw_token=raw, new_password=NEW_PASSWORD
        )


# --- email verification -----------------------------------------------------------------------


async def test_an_email_verification_token_cannot_be_used_twice_concurrently(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("verify-twice")
    async with identity_module._uow_factory() as uow:
        await uow.session.execute(
            text("UPDATE identity.users SET status = 'pending_verification' WHERE id = :u"),
            {"u": tenant.user.id},
        )
        raw = secrets.token_urlsafe(32)
        await uow.email_verification_tokens.add(
            EmailVerificationToken.create(
                user_id=tenant.user.id,
                token_hash=hash_for_lookup(
                    raw, secret_pepper=identity_module.email_verification_service._token_pepper
                ),
            )
        )
        await uow.commit()
    service = identity_module.email_verification_service

    _, second = await _stale_read_race(
        monkeypatch,
        SqlAlchemyEmailVerificationTokenRepository,
        lambda: service.verify_email(raw_token=raw),
        lambda: service.verify_email(raw_token=raw),
    )

    assert isinstance(second, TokenAlreadyUsedError), second
    assert await _scalar("SELECT status FROM identity.users WHERE id = :u", u=tenant.user.id) == "active"


# --- Discord server setup code ----------------------------------------------------------------


async def test_a_server_setup_code_cannot_link_two_servers(http_env, monkeypatch) -> None:
    tenant = await http_env.create_tenant("setup-twice")
    service = discord_integration_module.discord_setup_service
    raw_code = secrets.token_urlsafe(16)
    async with discord_integration_module._uow_factory() as uow:
        await uow.guild_setup_tokens.add(
            GuildSetupToken.create(
                org_id=tenant.org_id,
                requested_by_user_id=tenant.user.id,
                token_hash=hash_for_lookup(raw_code, secret_pepper=service._token_pepper),
            )
        )
        await uow.commit()
    guild_a, guild_b = (str(uuid.uuid4().int)[:18] for _ in range(2))

    try:
        _, second = await _stale_read_race(
            monkeypatch,
            SqlAlchemyGuildSetupTokenRepository,
            lambda: service.complete_setup(
                raw_code=raw_code, discord_guild_id=guild_a,
                discord_guild_name="A", discord_user_id="1",
            ),
            lambda: service.complete_setup(
                raw_code=raw_code, discord_guild_id=guild_b,
                discord_guild_name="B", discord_user_id="2",
            ),
        )

        assert isinstance(second, SetupCodeAlreadyUsedError), second
        assert await _scalar(
            "SELECT count(*) FROM discord_integration.guild_links WHERE org_id = :o", o=tenant.org_id
        ) == 1
    finally:
        async with identity_module._uow_factory() as uow:
            await uow.session.execute(
                text("DELETE FROM discord_integration.guild_links WHERE discord_guild_id IN (:a, :b)"),
                {"a": guild_a, "b": guild_b},
            )
            await uow.commit()


# --- organization invitation ------------------------------------------------------------------


async def _invitation(tenant) -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    email = f"invitee-{uuid.uuid4().hex[:10]}@example.com"
    async with identity_module._uow_factory() as uow:
        role = Role.create_custom_role(org_id=OrgId(tenant.org_id), name=f"member-{uuid.uuid4().hex[:6]}")
        await uow.roles.add(role)
        await uow.flush()
        await uow.organization_invitations.add(
            OrganizationInvitation.create(
                org_id=OrgId(tenant.org_id),
                email=Email(email),
                role_id=role.id,
                invited_by_user_id=tenant.user.id,
                token_hash=hash_for_lookup(
                    raw, secret_pepper=identity_module.organization_invitation_service._token_pepper
                ),
            )
        )
        await uow.commit()
    return raw, email


async def test_an_invitation_cannot_be_accepted_twice_from_a_stale_read(
    http_env, monkeypatch
) -> None:
    tenant = await http_env.create_tenant("invite-twice")
    raw, email = await _invitation(tenant)
    service = identity_module.organization_invitation_service

    def accept(name):
        return lambda: service.accept_invitation(
            raw_token=raw, password="Correct-Horse-Battery-9", display_name=name
        )

    _, second = await _stale_read_race(
        monkeypatch, SqlAlchemyOrganizationInvitationRepository, accept("first"), accept("second")
    )

    assert isinstance(second, TokenAlreadyUsedError), second
    assert await _scalar("SELECT count(*) FROM identity.users WHERE email = :e", e=email) == 1


async def test_two_simultaneous_acceptances_create_one_user_and_a_clean_refusal(
    http_env, monkeypatch
) -> None:
    """Both requests past the token read before either commits: the first pauses right after
    inserting its user, the second runs concurrently."""
    tenant = await http_env.create_tenant("invite-overlap")
    raw, email = await _invitation(tenant)
    service = identity_module.organization_invitation_service
    gate = PauseFirstCall()
    monkeypatch.setattr(IdentityUnitOfWork, "flush", gate.wrap(IdentityUnitOfWork.flush))

    first = asyncio.create_task(
        service.accept_invitation(raw_token=raw, password="Correct-Horse-Battery-9", display_name="a")
    )
    await asyncio.wait_for(gate.reached.wait(), GATE_TIMEOUT)
    second = asyncio.create_task(
        service.accept_invitation(raw_token=raw, password="Correct-Horse-Battery-9", display_name="b")
    )
    await asyncio.sleep(0.5)
    gate.release.set()
    first_result, second_result = await asyncio.wait_for(
        asyncio.gather(first, second, return_exceptions=True), 30
    )

    assert not isinstance(first_result, Exception), first_result
    assert isinstance(second_result, TokenAlreadyUsedError), repr(second_result)
    assert await _scalar("SELECT count(*) FROM identity.users WHERE email = :e", e=email) == 1
