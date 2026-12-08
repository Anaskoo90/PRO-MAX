"""Ending other logins after a credential change (review finding M2).

Changing the password, or enabling/disabling MFA, is what a user does when they suspect an
account compromise. Until now none of these ended existing logins: a refresh token stolen
earlier kept minting new access tokens until its absolute deadline (up to 90 days).

``end_other_logins`` revokes every live session of the user except the login (token family)
that made the change. It must be called in the same unit of work, AFTER the user row was
updated: that UPDATE holds the user row lock, which refresh() also needs (FOR SHARE), so a
concurrent rotation either committed before (its successor is revoked here) or waits and then
finds its token revoked. The current login is kept because the request proved the current
password / second factor on a live access token of that very session; if that device itself
is compromised, the user can end it from the session list.
"""

from __future__ import annotations

from app.identity.domain.audit import AuditEventCategory, AuditLogRecord
from app.identity.domain.entities import User
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId


async def end_other_logins(
    uow, *, user: User, current_session_id: EntityId | None, reason: str
) -> int:
    keep_family_id = None
    if current_session_id is not None:
        current = await uow.sessions.get_by_id(current_session_id)
        if current is not None and current.user_id == user.id and current.is_active():
            keep_family_id = current.family_id
    revoked = await uow.sessions.revoke_all_for_user_except_family(user.id, keep_family_id)
    # Counts only: no token, hash or session identifier of other devices is recorded.
    await uow.audit_logs.add(
        AuditLogRecord.create(
            org_id=OrgId(user.org_id),
            category=AuditEventCategory.AUTHENTICATION,
            action=f"other_sessions_revoked_after_{reason}",
            actor_user_id=UserId(user.id),
            resource_type="user",
            resource_id=str(user.id),
            metadata={
                "revoked_sessions": revoked,
                "kept_current_login": keep_family_id is not None,
            },
        )
    )
    return revoked
