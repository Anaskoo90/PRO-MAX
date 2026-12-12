"""Task comments: a team's conversation on a task.

A comment belongs to one task and its organization. Only its author edits it; its author
or a project manager deletes it (soft delete: the row stays for the audit trail, the text
is cleared). Bodies are plain text, trimmed, 1-5000 characters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.platform_core.errors.domain_exceptions import BusinessRuleViolationError, EntityNotFoundError
from app.platform_core.shared_kernel.error_codes import ErrorCode
from app.platform_core.shared_kernel.types import EntityId, OrgId, UserId
from app.platform_core.shared_kernel.utils import new_uuid7, utcnow

MAX_COMMENT_LENGTH = 5000
MAX_MENTIONS = 20


class TaskCommentNotFoundError(EntityNotFoundError):
    def __init__(self, comment_id: object) -> None:
        super().__init__("TaskComment", comment_id)


class InvalidTaskCommentError(BusinessRuleViolationError):
    def __init__(self, message: str) -> None:
        super().__init__("task_comment_invalid", message)


class TaskCommentNotEditableError(BusinessRuleViolationError):
    code = ErrorCode.FORBIDDEN

    def __init__(self, message: str) -> None:
        super().__init__("task_comment_not_editable", message)


def clean_body(body: str) -> str:
    text = (body or "").strip()
    if not text:
        raise InvalidTaskCommentError("A comment cannot be empty")
    if len(text) > MAX_COMMENT_LENGTH:
        raise InvalidTaskCommentError(f"A comment can have at most {MAX_COMMENT_LENGTH} characters")
    return text


@dataclass
class TaskComment:
    id: EntityId
    task_id: EntityId
    org_id: OrgId
    author_user_id: UserId
    body: str
    created_at: datetime
    edited_at: datetime | None = None
    deleted_at: datetime | None = None

    @classmethod
    def create(cls, *, task_id: EntityId, org_id: OrgId, author_user_id: UserId, body: str) -> "TaskComment":
        return cls(
            id=EntityId(new_uuid7()), task_id=task_id, org_id=org_id, author_user_id=author_user_id,
            body=clean_body(body), created_at=utcnow(),
        )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def edit(self, *, actor_user_id: UserId, body: str) -> None:
        if self.is_deleted:
            raise TaskCommentNotEditableError("A deleted comment cannot be edited")
        if actor_user_id != self.author_user_id:
            raise TaskCommentNotEditableError("Only the author can edit a comment")
        self.body = clean_body(body)
        self.edited_at = utcnow()

    def delete(self) -> None:
        if self.is_deleted:
            return
        self.body = ""
        self.deleted_at = utcnow()
