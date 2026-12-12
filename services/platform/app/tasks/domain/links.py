"""A task's links to a store order or a ticket (in the ticket system).

The link stores only the kind and the target's id; the target is checked to exist in the
same organization (and to be visible to whoever adds the link) when the link is made.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError, EntityNotFoundError
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow

MAX_LINKS_PER_TASK = 20


class LinkKind(StrEnum):
    ORDER = "order"
    TICKET = "ticket"


class InvalidTaskLinkError(BusinessRuleViolationError):
    def __init__(self, message: str) -> None:
        super().__init__("task_link_invalid", message)


class TaskLinkNotFoundError(EntityNotFoundError):
    def __init__(self, link_id: object) -> None:
        super().__init__("TaskLink", link_id)


@dataclass
class TaskLink:
    id: EntityId
    task_id: EntityId
    org_id: OrgId
    kind: LinkKind
    target_id: EntityId
    created_by_user_id: UserId
    created_at: datetime

    @classmethod
    def create(cls, *, task_id: EntityId, org_id: OrgId, kind: str, target_id: EntityId,
               created_by_user_id: UserId) -> "TaskLink":
        try:
            link_kind = LinkKind(kind)
        except ValueError as exc:
            raise InvalidTaskLinkError("A task can be linked to an order or a ticket") from exc
        return cls(id=EntityId(new_uuid7()), task_id=task_id, org_id=org_id, kind=link_kind, target_id=target_id,
                   created_by_user_id=created_by_user_id, created_at=utcnow())
