"""Expired-session cleanup (review finding C13).

identity.sessions grows with every login and every refresh-token rotation and nothing
removed rows. This job deletes logins (token families) that can never be used again:

* only whole families, and only when none of their sessions is live (unrevoked and
  unexpired) - re-checked inside the DELETE statement itself;
* only once the family's root (the login's first session) is older than the login's
  absolute lifetime (AuthPolicy: 7 days, 90 with remember-me) plus a retention period.
  The root carries the family's deadline, and rotated rows of a living family are what
  replay detection relies on, so neither is ever deleted while the login could be alive;
* in batches, each its own short transaction: families whose root row is locked by an
  active transaction are skipped (SKIP LOCKED), other row locks are waited for at most
  ``lock_timeout_ms``, and a cluster-wide advisory lock makes concurrent runs (several
  replicas, or the CLI next to the scheduler) skip rather than collide.

Idempotent: a run that finds nothing to delete changes nothing. Each run logs a report.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import timedelta

from sqlalchemy.exc import DBAPIError

from app.identity.application.authentication import AuthPolicy
from app.platform_core.logging.logger import get_logger
from app.platform_core.shared_kernel.utils import utcnow

_logger = get_logger("identity.session_cleanup")


@dataclass(frozen=True, slots=True)
class SessionCleanupConfig:
    retention: timedelta = timedelta(days=30)
    batch_size: int = 500
    max_batches_per_run: int = 200
    lock_timeout_ms: int = 2000


@dataclass(slots=True)
class SessionCleanupReport:
    families_deleted: int = 0
    sessions_deleted: int = 0
    batches: int = 0
    lock_timeouts: int = 0
    families_skipped_locked: int = 0  # had a row locked by another transaction; retried next run
    skipped_concurrent_run: bool = False
    reached_batch_limit: bool = False
    duration_ms: float = 0.0
    errors: list[str] = field(default_factory=list)

    def as_log_fields(self) -> dict:
        return asdict(self)


class SessionCleanupService:
    def __init__(self, *, uow_factory, policy: AuthPolicy, config: SessionCleanupConfig) -> None:
        self._uow_factory = uow_factory
        self._policy = policy
        self._config = config
        self.last_report: SessionCleanupReport | None = None

    async def run_once(self) -> SessionCleanupReport:
        report = SessionCleanupReport()
        started = time.monotonic()
        keep_normal = self._policy.max_session_lifetime + self._config.retention
        keep_remember_me = self._policy.max_session_lifetime_remember_me + self._config.retention
        skipped: list = []  # families with a locked row: excluded for the rest of this run
        try:
            while report.batches < self._config.max_batches_per_run:
                try:
                    async with self._uow_factory() as uow:
                        result = await uow.sessions.delete_dead_families(
                            now=utcnow(),
                            keep_normal=keep_normal,
                            keep_remember_me=keep_remember_me,
                            limit=self._config.batch_size,
                            lock_timeout_ms=self._config.lock_timeout_ms,
                            exclude_family_ids=skipped,
                        )
                        await uow.commit()
                except DBAPIError as error:
                    if "lock" in str(error).lower() and "timeout" in str(error).lower():
                        report.lock_timeouts += 1  # rolled back; those rows wait for the next run
                        break
                    raise
                if result is None:
                    report.skipped_concurrent_run = True
                    break
                families, rows, newly_skipped = result
                report.batches += 1
                report.families_deleted += families
                report.sessions_deleted += rows
                skipped.extend(newly_skipped)
                report.families_skipped_locked = len(skipped)
                if families + len(newly_skipped) < self._config.batch_size:
                    break  # fewer candidates than a full batch: nothing more to do now
            else:
                report.reached_batch_limit = True
        except Exception as error:  # logged with the partial report, then re-raised
            report.errors.append(type(error).__name__)
            report.duration_ms = round((time.monotonic() - started) * 1000, 1)
            self.last_report = report
            await _logger.aerror("session_cleanup_failed", **report.as_log_fields(), exc_info=True)
            raise
        report.duration_ms = round((time.monotonic() - started) * 1000, 1)
        self.last_report = report
        await _logger.ainfo("session_cleanup_completed", **report.as_log_fields())
        if report.families_skipped_locked or report.lock_timeouts:
            # Visible signal for operators: something keeps rows of dead logins locked.
            await _logger.awarning(
                "session_cleanup_rows_locked",
                families_skipped_locked=report.families_skipped_locked,
                lock_timeouts=report.lock_timeouts,
            )
        return report
