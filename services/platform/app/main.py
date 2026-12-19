"""
Composition root: wires platform_core and every bounded context into a
single FastAPI application.

Each bounded context's composition module (e.g. app.identity.composition)
exposes `register(container)` + `mount(app)`, following the
ModuleRegistration protocol in platform_core.di.registration.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.platform_core.api.cors import cors_middleware_options
from app.platform_core.api.documentation import api_documentation_options
from app.platform_core.configuration.settings import get_settings
from app.platform_core.di.container import ServiceContainer
from app.platform_core.di.lifecycle import LifecycleManager
from app.platform_core.errors.handlers import register_exception_handlers
from app.platform_core.logging.correlation import CorrelationIdMiddleware
from app.platform_core.logging.logger import configure_logging, get_logger
from app.platform_core.logging.request_logging import RequestLoggingMiddleware
from app.platform_core.messaging.bus import MessageBus
from app.platform_core.messaging.runtime import MessagingRuntime
from app.platform_core.observability.health import (
    DependencyCheckResult,
    HealthCheckRegistry,
    HealthStatus,
)

settings = get_settings()
configure_logging(settings.environment)
logger = get_logger("app.main")

container = ServiceContainer()
lifecycle = LifecycleManager()
health_registry = HealthCheckRegistry()
messaging_runtime = MessagingRuntime(settings)
health_registry.register(messaging_runtime.health_check)

from app.ai_gateway.composition import AI_PERMISSION_CATALOG, AiGatewayModule  # noqa: E402
from app.boards.composition import BOARDS_PERMISSION_CATALOG, BoardsModule  # noqa: E402
from app.discord_integration.composition import (  # noqa: E402
    DISCORD_PERMISSION_CATALOG,
    DiscordIntegrationModule,
)
from app.discord_integration.settings import DiscordIntegrationSettings  # noqa: E402
from app.identity.composition import IdentityModule  # noqa: E402  (after settings/logging setup)
from app.notifications.composition import NotificationsModule  # noqa: E402
from app.projects.composition import PROJECTS_PERMISSION_CATALOG, ProjectsModule  # noqa: E402
from app.tasks.composition import TASKS_PERMISSION_CATALOG, TasksModule  # noqa: E402
from app.ticket_system.composition import (  # noqa: E402
    TICKET_PERMISSION_CATALOG,
    TicketSystemModule,
)
from app.workflow_engine.composition import (  # noqa: E402
    WORKFLOW_PERMISSION_CATALOG,
    WorkflowEngineModule,
)

identity_module = IdentityModule(settings)
health_registry.register(identity_module.redis_health_check)
notifications_module = NotificationsModule(settings, identity_module)
projects_module = ProjectsModule(settings, identity_module)
tasks_module = TasksModule(settings, identity_module, projects_module)
boards_module = BoardsModule(settings, identity_module, projects_module, tasks_module)
workflow_engine_module = WorkflowEngineModule(
    settings, identity_module, projects_module, tasks_module, boards_module
)
discord_integration_module = DiscordIntegrationModule(
    DiscordIntegrationSettings(), identity_module
)
ticket_system_module = TicketSystemModule(settings, identity_module, discord_integration_module)
ai_gateway_module = AiGatewayModule(settings, identity_module)

# Tasks link to orders and tickets; the ticket system is built after Tasks, so wire it here.
from app.tasks.infrastructure.ticket_links_adapter import TicketSystemLinkTargets  # noqa: E402

tasks_module.task_link_service.set_resolver(
    TicketSystemLinkTargets(
        order_service=ticket_system_module.order_service,
        ticket_service=ticket_system_module.ticket_lifecycle_service,
    )
)


@asynccontextmanager
async def _db_engine():
    engine = create_async_engine(str(settings.database_url), **settings.db_pool_options())
    container.register_instance(AsyncEngine, engine)

    async def _check() -> DependencyCheckResult:
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return DependencyCheckResult(name="database", status=HealthStatus.HEALTHY)
        except Exception as exc:
            return DependencyCheckResult(
                name="database", status=HealthStatus.UNHEALTHY, detail=str(exc)
            )

    health_registry.register(_check)
    try:
        yield engine
    finally:
        await engine.dispose()


@asynccontextmanager
async def lifespan(app: FastAPI):
    lifecycle.register(_db_engine)
    await lifecycle.startup()
    await messaging_runtime.start()
    await identity_module.seed(
        extra_permissions=(
            *PROJECTS_PERMISSION_CATALOG, *TASKS_PERMISSION_CATALOG, *BOARDS_PERMISSION_CATALOG,
            *WORKFLOW_PERMISSION_CATALOG, *DISCORD_PERMISSION_CATALOG, *TICKET_PERMISSION_CATALOG,
            *AI_PERMISSION_CATALOG,
        )
    )
    await identity_module.job_scheduler.start()
    await tasks_module.job_scheduler.start()
    await boards_module.job_scheduler.start()
    await workflow_engine_module.job_scheduler.start()
    await ticket_system_module.job_scheduler.start()
    await logger.ainfo("platform_core_startup_complete", environment=settings.environment)
    try:
        yield
    finally:
        await ticket_system_module.job_scheduler.stop()
        await workflow_engine_module.job_scheduler.stop()
        await boards_module.job_scheduler.stop()
        await tasks_module.job_scheduler.stop()
        await identity_module.job_scheduler.stop()
        await messaging_runtime.stop()
        await ai_gateway_module.shutdown()
        await ticket_system_module.shutdown()
        await discord_integration_module.shutdown()
        await workflow_engine_module.shutdown()
        await boards_module.shutdown()
        await tasks_module.shutdown()
        await projects_module.shutdown()
        await notifications_module.shutdown()
        await identity_module.shutdown()
        await lifecycle.shutdown()
        await logger.ainfo("platform_core_shutdown_complete")


def create_app() -> FastAPI:
    app = FastAPI(
        title="GuildDesk Platform",
        version=settings.api_version,
        lifespan=lifespan,
        **api_documentation_options(settings),
    )

    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(CorrelationIdMiddleware)
    cors_options = cors_middleware_options(
        configured=settings.cors_allowed_origins, environment=settings.environment
    )
    if cors_options is not None:
        # Outermost middleware: answers OPTIONS preflights before logging,
        # authentication or CSRF checks run. See platform_core/api/cors.py.
        app.add_middleware(CORSMiddleware, **cors_options)
    register_exception_handlers(app)

    container.register_instance(MessageBus, messaging_runtime.message_bus)

    identity_module.register(container)
    identity_module.mount(app)
    notifications_module.register(container)
    notifications_module.mount(app)
    projects_module.register(container)
    projects_module.mount(app)
    tasks_module.register(container)
    tasks_module.mount(app)
    boards_module.register(container)
    boards_module.mount(app)
    workflow_engine_module.register(container)
    workflow_engine_module.mount(app)
    discord_integration_module.register(container)
    discord_integration_module.mount(app)
    ticket_system_module.register(container)
    ticket_system_module.mount(app)
    ai_gateway_module.register(container)
    ai_gateway_module.mount(app)

    @app.get("/health/live", tags=["observability"])
    async def liveness() -> dict[str, str]:
        status = await health_registry.liveness()
        return {"status": status.value}

    @app.get("/health/ready", tags=["observability"])
    async def readiness(response: Response) -> dict[str, str]:
        readiness_status = await health_registry.readiness()
        if readiness_status == HealthStatus.UNHEALTHY:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": readiness_status.value}

    @app.get("/health", tags=["observability"])
    async def health() -> dict[str, object]:
        # Public: names and statuses only. Failure details (exception text with hosts and
        # ports) go to the server log, never into the response.
        return await health_registry.public_report()

    return app


app = create_app()
