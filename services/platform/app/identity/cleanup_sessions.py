"""Run the expired-session cleanup once, from the command line (cron, a Kubernetes
CronJob, or an operator), independently of the in-process scheduler:

    python -m app.identity.cleanup_sessions

Prints the run report as one JSON line; exit status 1 if the run failed. Safe to run next
to the scheduler and on several replicas at once (a cluster-wide advisory lock makes
concurrent runs skip).
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.identity.application.authentication import AuthPolicy
from app.identity.application.session_cleanup import SessionCleanupConfig, SessionCleanupService
from app.identity.infrastructure.unit_of_work import IdentityUnitOfWork
from app.platform_core.configuration.settings import get_settings


async def _main() -> int:
    settings = get_settings()
    engine = create_async_engine(str(settings.database_url), **settings.db_pool_options())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    service = SessionCleanupService(
        uow_factory=lambda: IdentityUnitOfWork(factory),
        # Cleanup reads only the lifetimes; the pepper is still the deployment's own.
        policy=AuthPolicy(refresh_token_pepper=settings.token_hash_pepper.get_secret_value()),
        config=SessionCleanupConfig(
            retention=timedelta(days=settings.session_cleanup_retention_days),
            batch_size=settings.session_cleanup_batch_size,
            max_batches_per_run=settings.session_cleanup_max_batches_per_run,
        ),
    )
    try:
        report = await service.run_once()
    except Exception as error:  # the service already logged the details
        print(json.dumps({"ok": False, "error": type(error).__name__}))
        return 1
    finally:
        await engine.dispose()
    print(json.dumps({"ok": True, **report.as_log_fields()}))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
