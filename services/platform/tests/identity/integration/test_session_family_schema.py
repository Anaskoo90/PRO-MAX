# ruff: noqa: E501, F811  -- long SQL literals; `http_env` is a fixture import (see the other *_http tests).
"""P0-2: the database itself enforces the session-family invariants (real PostgreSQL).

Application bugs must not be able to fork a token family, mark a session
rotated without revoking it, or reuse a refresh-token hash.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.http_harness import API, http_env  # noqa: F401  (http_env is a fixture)

pytestmark = pytest.mark.asyncio(loop_scope="session")

_COPY_ROW = (
    "INSERT INTO identity.sessions (id, user_id, refresh_token_hash, device_info, ip_address, remember_me, "
    "created_at, expires_at, {family_col}) "
    "SELECT gen_random_uuid(), user_id, {hash_expr}, device_info, ip_address, remember_me, now(), expires_at{family_val} "
    "FROM identity.sessions WHERE user_id = :u AND revoked_at IS NULL LIMIT 1"
)


async def _rows(env, user_id):
    async with env.make_uow() as uow:
        result = await uow.session.execute(
            text(
                "SELECT id, family_id, rotated_at, revoked_at FROM identity.sessions "
                "WHERE user_id = :u ORDER BY created_at"
            ),
            {"u": user_id},
        )
        return result.all()


async def _expect_integrity_error(env, statement: str, params: dict) -> None:
    async with env.make_uow() as uow:
        with pytest.raises(IntegrityError):
            await uow.session.execute(text(statement), params)
            await uow.session.flush()
        await uow.rollback()


async def test_a_login_row_is_its_own_family_and_is_not_rotated(http_env) -> None:
    tenant = await http_env.create_tenant("schema-login")
    await http_env.login_ok(tenant)

    (row,) = await _rows(http_env, tenant.user.id)

    assert row.family_id == row.id
    assert row.rotated_at is None and row.revoked_at is None


async def test_a_rotation_row_pair_shares_the_family_and_marks_the_predecessor_rotated(
    http_env,
) -> None:
    tenant = await http_env.create_tenant("schema-rotate")
    tokens = await http_env.login_ok(tenant)
    rotated = await http_env.client.post(
        f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert rotated.status_code == 200

    old, new = await _rows(http_env, tenant.user.id)

    assert new.family_id == old.family_id == old.id
    assert old.rotated_at is not None and old.revoked_at is not None
    assert new.rotated_at is None and new.revoked_at is None


async def test_the_database_refuses_a_second_active_session_in_the_same_family(http_env) -> None:
    tenant = await http_env.create_tenant("schema-fork")
    await http_env.login_ok(tenant)

    await _expect_integrity_error(
        http_env,
        _COPY_ROW.format(
            family_col="family_id",
            hash_expr="'fork-' || gen_random_uuid()::text",
            family_val=", family_id",
        ),
        {"u": tenant.user.id},
    )


async def test_the_database_refuses_a_rotated_session_that_is_not_revoked(http_env) -> None:
    tenant = await http_env.create_tenant("schema-check")
    await http_env.login_ok(tenant)

    await _expect_integrity_error(
        http_env,
        "UPDATE identity.sessions SET rotated_at = now() WHERE user_id = :u AND revoked_at IS NULL",
        {"u": tenant.user.id},
    )


async def test_the_database_refuses_a_duplicate_refresh_token_hash(http_env) -> None:
    tenant = await http_env.create_tenant("schema-hash")
    await http_env.login_ok(tenant)

    await _expect_integrity_error(
        http_env,
        _COPY_ROW.format(
            family_col="family_id", hash_expr="refresh_token_hash", family_val=", gen_random_uuid()"
        ),
        {"u": tenant.user.id},
    )


async def test_a_row_written_without_the_new_columns_still_gets_a_family(http_env) -> None:
    """Rolling-deploy compatibility: code that predates the columns keeps inserting sessions."""
    tenant = await http_env.create_tenant("schema-compat")
    await http_env.login_ok(tenant)
    async with http_env.make_uow() as uow:
        # An INSERT that names none of the new columns, exactly what pre-migration code executes.
        await uow.session.execute(
            text(
                "INSERT INTO identity.sessions (id, user_id, refresh_token_hash, device_info, ip_address, "
                "remember_me, created_at, expires_at) "
                "SELECT gen_random_uuid(), user_id, 'old-code-' || gen_random_uuid()::text, device_info, ip_address, "
                "remember_me, now(), expires_at FROM identity.sessions WHERE user_id = :u LIMIT 1"
            ),
            {"u": tenant.user.id},
        )
        await uow.commit()

    rows = await _rows(http_env, tenant.user.id)

    assert len(rows) == 2 and all(r.family_id is not None for r in rows)
    assert rows[0].family_id != rows[1].family_id
