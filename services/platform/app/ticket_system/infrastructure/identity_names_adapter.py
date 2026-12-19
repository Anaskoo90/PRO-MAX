"""Anti-corruption layer: display names of an organization's active members, from Identity."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID


class IdentityMemberNamesAdapter:
    def __init__(self, identity_uow_factory: Callable) -> None:
        self._identity_uow_factory = identity_uow_factory

    async def display_name(self, *, org_id: UUID, user_id: UUID) -> str | None:
        async with self._identity_uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
        if user is None or user.org_id != org_id or str(getattr(user.status, "value", user.status)) != "active":
            return None
        return user.display_name

    async def active_member(self, *, org_id: UUID, user_id: UUID) -> tuple[str, str] | None:
        """(email, display name) of an active member of this organization, else None."""
        async with self._identity_uow_factory() as uow:
            user = await uow.users.get_by_id(user_id)
        if user is None or user.org_id != org_id or str(getattr(user.status, "value", user.status)) != "active":
            return None
        return str(user.email), user.display_name or str(user.email)
