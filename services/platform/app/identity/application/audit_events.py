"""Organization audit entries for account-security and team changes.

Written through the caller's unit of work, so an entry is committed together with the
change it records (and not at all if that change fails). Metadata never holds passwords,
tokens, token hashes or full email addresses.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.identity.domain.audit import AuditEventCategory, AuditLogRecord
from app.platform_core.shared_kernel.types import OrgId, UserId


def mask_email(address: str) -> str:
    """a***@example.com: enough to recognise the address, not to harvest it."""
    local, _, domain = str(address).partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


async def record(
    uow,
    *,
    org_id: UUID,
    category: AuditEventCategory,
    action: str,
    actor_user_id: UUID | None,
    resource_type: str,
    resource_id: UUID | str,
    ip_address: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    await uow.audit_logs.add(
        AuditLogRecord.create(
            org_id=OrgId(org_id),
            category=category,
            action=action,
            actor_user_id=UserId(actor_user_id) if actor_user_id is not None else None,
            resource_type=resource_type,
            resource_id=str(resource_id),
            ip_address=ip_address,
            metadata=metadata or {},
        )
    )
