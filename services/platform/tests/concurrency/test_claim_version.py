"""Edge cases of ``claim_version`` (single rolled-back session, real PostgreSQL)."""

from __future__ import annotations

import pytest
from app.platform_core.errors.domain_exceptions import ConcurrencyConflictError
from app.platform_core.shared_kernel.types import EntityId, OrgId
from app.platform_core.shared_kernel.utils import new_uuid7
from app.tasks.domain.entities import Task

pytestmark = pytest.mark.asyncio


def _task(title: str = "t") -> Task:
    return Task.create(project_id=EntityId(new_uuid7()), org_id=OrgId(new_uuid7()), title=title)


async def test_update_of_a_missing_row_raises_value_error_not_a_conflict(rolled_back_uow) -> None:
    ghost = _task()  # never added
    with pytest.raises(ValueError, match="not found for update"):
        await rolled_back_uow.tasks.update(ghost)


async def test_stale_version_raises_conflict_and_leaves_the_stored_row_untouched(
    rolled_back_uow,
) -> None:
    uow = rolled_back_uow
    task = _task("v1")
    await uow.tasks.add(task)
    await uow.session.flush()
    stale = await uow.tasks.get_by_id(task.id)
    fresh = await uow.tasks.get_by_id(task.id)
    fresh.title = "winner"
    await uow.tasks.update(fresh)  # version 1 -> 2
    stale.title = "loser"
    with pytest.raises(ConcurrencyConflictError):
        await uow.tasks.update(stale)  # still believes version 1
    stored = await uow.tasks.get_by_id(task.id)
    assert (stored.title, stored.version) == ("winner", 2)


async def test_add_then_update_in_one_transaction_works(rolled_back_uow) -> None:
    uow = rolled_back_uow
    task = _task("created")
    await uow.tasks.add(task)  # pending, not yet flushed
    task.title = "renamed"
    await uow.tasks.update(task)  # must see its own pending insert (autoflush)
    stored = await uow.tasks.get_by_id(task.id)
    assert stored.title == "renamed"
    assert stored.version == task.version == 2


async def test_sequential_updates_advance_the_version_each_time(rolled_back_uow) -> None:
    uow = rolled_back_uow
    task = _task("a")
    await uow.tasks.add(task)
    await uow.session.flush()
    for expected, title in ((2, "b"), (3, "c"), (4, "d")):
        task.title = title
        await uow.tasks.update(task)
        assert task.version == expected
    stored = await uow.tasks.get_by_id(task.id)
    assert (stored.title, stored.version) == ("d", 4)
