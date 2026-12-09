"""Database-enforced optimistic concurrency, shared by every aggregate repository.

Why this exists
---------------
The aggregate repositories used to validate the loaded version with a
read-then-compare in Python (``row.version != entity.version``) and then
write with an UPDATE that carried no version predicate. Two transactions that
overlapped (both compared before either wrote) therefore both committed, and
the second silently overwrote the first (a lost update). The check only caught
conflicts that had already committed before the re-read.

``claim_version`` closes that window by claiming the version with a single
conditional UPDATE::

    UPDATE <table> SET version = :expected + 1
    WHERE id = :id AND version = :expected
    RETURNING id

The statement is atomic and takes the row lock, so a concurrent writer waits
for the first transaction and then fails the predicate instead of overwriting.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform_core.errors.domain_exceptions import ConcurrencyConflictError


async def claim_version(
    session: AsyncSession,
    model: Any,
    entity_id: Any,
    expected_version: int,
    *,
    entity_name: str,
) -> Any:
    """Atomically move the row from ``expected_version`` to ``expected_version + 1``.

    Returns the ORM row so the caller can copy the aggregate's new state onto
    it. Raises ``ConcurrencyConflictError`` when the stored version is no
    longer ``expected_version`` (someone else updated it first) and
    ``ValueError`` when the row does not exist at all.

    The caller remains responsible for mapping the entity onto the returned
    row, setting ``row.version = expected_version + 1`` and advancing the
    in-memory aggregate's own version, exactly as before.
    """
    claimed = await session.execute(
        update(model)
        .where(model.id == entity_id, model.version == expected_version)
        .values(version=expected_version + 1)
        .returning(model.id)
        .execution_options(synchronize_session=False)
    )
    if claimed.first() is None:
        exists = (await session.execute(select(model.id).where(model.id == entity_id))).first()
        if exists is None:
            raise ValueError(f"{entity_name} {entity_id} not found for update")
        raise ConcurrencyConflictError(entity_name, entity_id)
    row = await session.get(model, entity_id)
    if row is None:  # pragma: no cover - the claim above just matched this row
        raise ValueError(f"{entity_name} {entity_id} not found for update")
    return row
