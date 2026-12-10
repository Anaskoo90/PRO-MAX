from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from app.boards.infrastructure.orm_models import BoardsBase
from app.identity.infrastructure.orm_models import IdentityBase
from app.notifications.infrastructure.orm_models import NotificationsBase
from app.platform_core.configuration.settings import get_settings
from app.platform_core.persistence.schema_invariants import assert_invariants
from app.projects.infrastructure.orm_models import ProjectsBase
from app.tasks.infrastructure.orm_models import TasksBase
from app.workflow_engine.infrastructure.orm_models import WorkflowEngineBase
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Each bounded context's Base metadata is combined here as the context is
# implemented (app.crm.infrastructure.orm_models.CrmBase, ...) — Identity,
# Projects & Workspaces, Tasks & Work Management, Boards & Agile
# Management, and Workflow Engine so far.
target_metadata = [
    IdentityBase.metadata,
    NotificationsBase.metadata,
    ProjectsBase.metadata,
    TasksBase.metadata,
    BoardsBase.metadata,
    WorkflowEngineBase.metadata,
]

_VERSION_TABLE_SCHEMA = "identity"

settings = get_settings()
# Alembic's config is a ConfigParser with %-interpolation: a URL-encoded password character
# ("%40" for "@") would raise "invalid interpolation syntax" with the whole URL, password
# included, in the message. "%%" reads back as "%", so the engine gets the exact URL.
config.set_main_option("sqlalchemy.url", str(settings.database_url).replace("%", "%%"))


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=_VERSION_TABLE_SCHEMA,
        include_schemas=True,
    )
    with context.begin_transaction():
        # Alembic creates its version table before applying revision 0001.  A
        # brand-new database therefore needs the version-table schema before
        # 0001 gets a chance to create it itself.
        context.execute(f"CREATE SCHEMA IF NOT EXISTS {_VERSION_TABLE_SCHEMA}")
        context.run_migrations()


def _do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table_schema=_VERSION_TABLE_SCHEMA,
        include_schemas=True,
        # Review finding M1: each migration and its version stamp commit together. With one
        # transaction for the whole run, a migration that commits part of its work early
        # (autocommit_block, needed for CONCURRENTLY) could later have its stamp rolled back
        # by a failure in another migration, leaving objects and alembic_version disagreeing.
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.execute(f"CREATE SCHEMA IF NOT EXISTS {_VERSION_TABLE_SCHEMA}")
        context.run_migrations()
    # Whatever the run did (upgrade, downgrade, no-op), the database must hold every
    # security invariant its recorded revision requires; never report success otherwise.
    if connection.in_transaction():
        connection.commit()
    assert_invariants(connection)


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
