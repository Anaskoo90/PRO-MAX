"""
Ticket System composition root: wires domain/application/infrastructure/
presentation together and exposes the hooks app/main.py needs —
`register` (DI container), `mount` (FastAPI routers + dependency
overrides).

Phase 1A needed no new permissions (create/read/update already existed in
Identity's own catalog). Phase 1B adds TICKET_PERMISSION_CATALOG
(ticket:claim, ticket:manage_categories), since claim/transfer/category
management have no existing equivalent to reuse.

Takes IdentityModule and DiscordIntegrationModule as constructor
dependencies — the composition root is the one place cross-context wiring
is allowed. Reuses Identity's real PermissionEvaluator instance
(OrgPermissionCheckerPort, structural match, no adapter needed) and wraps
Discord Integration's DiscordSetupService with this context's own
DiscordIntegrationGuildResolverAdapter (an Anti-Corruption Layer, not a
modification of Discord Integration).
"""

from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.discord_integration.composition import DiscordIntegrationModule
from app.identity.composition import IdentityModule
from app.platform_core.configuration.settings import PlatformSettings
from app.platform_core.di.container import ServiceContainer
from app.platform_core.events.dispatcher import EventDispatcher
from app.ticket_system.application.ticket_attachments import TicketAttachmentService
from app.ticket_system.application.ticket_categories import TicketCategoryService
from app.platform_core.jobs.scheduler import JobDefinition, JobScheduler
from app.ticket_system.application.distribution import DistributionService
from app.platform_core.errors.handlers import set_server_error_recorder
from app.ticket_system.application.ops import OpsMonitorService
from app.ticket_system.infrastructure.member_links_adapter import DiscordMemberLinksAdapter
from app.ticket_system.application.triage import TicketTriageService
from app.ticket_system.application.timeline import TicketTimelineService
from app.ticket_system.application.ticket_lifecycle import TicketLifecycleService
from app.ticket_system.application.orders import OrderService
from app.ticket_system.application.commissions import CommissionService
from app.ticket_system.application.customers import CustomerService
from app.ticket_system.application.reports import ReportService
from app.ticket_system.application.staffing import StaffingService
from app.ticket_system.application.discord_names import DiscordNameService
from app.ticket_system.infrastructure.identity_names_adapter import IdentityMemberNamesAdapter
from app.ticket_system.application.ticket_messages import TicketMessageService
from app.ticket_system.domain.audit import TicketAuditEventCategory
from app.ticket_system.infrastructure.discord_integration_adapter import (
    DiscordIntegrationGuildResolverAdapter,
)
from app.ticket_system.infrastructure.seed_data import TICKET_PERMISSION_CATALOG
from app.ticket_system.infrastructure.unit_of_work import TicketUnitOfWork
from app.ticket_system.presentation.server_errors import server_error_recorder
from app.ticket_system.presentation import (
    deps,
    ticket_bot_router,
    ticket_categories_router,
    commissions_router,
    customers_router,
    reports_router,
    orders_router,
    staffing_router,
    ops_router,
    discord_names_router,
    tickets_router,
)


_AUTO_ASSIGN_INTERVAL_SECONDS = 60
_OPS_CHECK_INTERVAL_SECONDS = 60


class TicketSystemModule:
    module_name = "ticket_system"

    def __init__(
        self, settings: PlatformSettings, identity_module: IdentityModule,
        discord_integration_module: DiscordIntegrationModule,
    ) -> None:
        self._settings = settings
        self._engine = create_async_engine(str(settings.database_url), **settings.db_pool_options())
        self._session_factory = async_sessionmaker(self._engine, expire_on_commit=False)

        self.dispatcher = EventDispatcher()

        def uow_factory() -> TicketUnitOfWork:
            return TicketUnitOfWork(self._session_factory)

        self._uow_factory = uow_factory
        identity_module.audit_log_query_service.register_source(
            source="ticket_system",
            uow_factory=uow_factory,
            category_type=TicketAuditEventCategory,
        )

        # --- Cross-context wiring (composition root only) ---
        permission_checker = identity_module.permission_evaluator
        guild_resolver = DiscordIntegrationGuildResolverAdapter(discord_integration_module.discord_setup_service)

        self.order_service = OrderService(uow_factory=uow_factory, permission_checker=permission_checker)
        self.commission_service = CommissionService(uow_factory=uow_factory, permission_checker=permission_checker)
        self.customer_service = CustomerService(uow_factory=uow_factory, permission_checker=permission_checker)
        self.report_service = ReportService(uow_factory=uow_factory, permission_checker=permission_checker,
                                            commissions=self.commission_service)
        self.staffing_service = StaffingService(
            uow_factory=uow_factory, permission_checker=permission_checker, guild_resolver=guild_resolver,
            member_names=IdentityMemberNamesAdapter(identity_module.create_unit_of_work),
        )
        self.discord_name_service = DiscordNameService(
            uow_factory=uow_factory, permission_checker=permission_checker, guild_resolver=guild_resolver,
        )
        self.ticket_lifecycle_service = TicketLifecycleService(
            uow_factory=uow_factory, dispatcher=self.dispatcher, permission_checker=permission_checker,
            guild_resolver=guild_resolver,
        )
        self.ticket_triage_service = TicketTriageService(
            uow_factory=uow_factory, permission_checker=permission_checker,
            members=IdentityMemberNamesAdapter(identity_module.create_unit_of_work),
            notification_dispatcher=identity_module.notification_dispatcher,
        )
        self.distribution_service = DistributionService(
            uow_factory=uow_factory, permission_checker=permission_checker,
            member_links=DiscordMemberLinksAdapter(discord_integration_module.member_link_service),
            members=IdentityMemberNamesAdapter(identity_module.create_unit_of_work),
            notification_dispatcher=identity_module.notification_dispatcher,
        )
        self.ops_monitor_service = OpsMonitorService(
            uow_factory=uow_factory, permission_checker=permission_checker,
            members=IdentityMemberNamesAdapter(identity_module.create_unit_of_work),
            notification_dispatcher=identity_module.notification_dispatcher,
        )
        # Handing over and sharing out tickets by shift, for organizations that turned it on;
        # and the check that tells owners when the bot or reply delivery stops.
        self.job_scheduler = JobScheduler()
        self.job_scheduler.register(JobDefinition(
            name="ticket_ops_check", func=self._ops_check, interval_seconds=_OPS_CHECK_INTERVAL_SECONDS,
        ))
        self.job_scheduler.register(JobDefinition(
            name="ticket_auto_assign", func=self._auto_assign, interval_seconds=_AUTO_ASSIGN_INTERVAL_SECONDS,
        ))
        self.ticket_timeline_service = TicketTimelineService(
            uow_factory=uow_factory, permission_checker=permission_checker,
        )
        self.ticket_category_service = TicketCategoryService(
            uow_factory=uow_factory, dispatcher=self.dispatcher, permission_checker=permission_checker,
            guild_resolver=guild_resolver,
        )
        self.ticket_message_service = TicketMessageService(
            uow_factory=uow_factory,
            permission_checker=permission_checker,
            guild_resolver=guild_resolver,
            member_names=IdentityMemberNamesAdapter(identity_module.create_unit_of_work),
        )
        self.ticket_attachment_service = TicketAttachmentService(
            uow_factory=uow_factory,
            permission_checker=permission_checker,
            guild_resolver=guild_resolver,
            file_storage=identity_module.file_storage,
        )

    async def _ops_check(self) -> None:
        await self.ops_monitor_service.check_all()

    async def _auto_assign(self) -> None:
        await self.distribution_service.run_all()

    def register(self, container: ServiceContainer) -> None:
        container.register_instance(TicketLifecycleService, self.ticket_lifecycle_service)
        container.register_instance(OrderService, self.order_service)
        container.register_instance(TicketCategoryService, self.ticket_category_service)
        container.register_instance(TicketMessageService, self.ticket_message_service)
        container.register_instance(
            TicketAttachmentService, self.ticket_attachment_service
        )

    async def shutdown(self) -> None:
        await self._engine.dispose()

    def mount(self, app: FastAPI) -> None:
        app.include_router(tickets_router.router)
        app.include_router(orders_router.router)
        app.include_router(commissions_router.router)
        app.include_router(reports_router.router)
        app.include_router(customers_router.router)
        app.include_router(staffing_router.router)
        app.include_router(ops_router.router)
        app.include_router(discord_names_router.router)
        app.include_router(ticket_categories_router.router)
        app.include_router(ticket_bot_router.router)

        app.dependency_overrides[deps.get_ticket_lifecycle_service] = lambda: self.ticket_lifecycle_service
        app.dependency_overrides[deps.get_ticket_triage_service] = lambda: self.ticket_triage_service
        app.dependency_overrides[deps.get_ticket_timeline_service] = lambda: self.ticket_timeline_service
        app.dependency_overrides[deps.get_order_service] = lambda: self.order_service
        app.dependency_overrides[deps.get_commission_service] = lambda: self.commission_service
        app.dependency_overrides[deps.get_report_service] = lambda: self.report_service
        app.dependency_overrides[deps.get_customer_service] = lambda: self.customer_service
        app.dependency_overrides[deps.get_staffing_service] = lambda: self.staffing_service
        app.dependency_overrides[deps.get_distribution_service] = lambda: self.distribution_service
        app.dependency_overrides[deps.get_ops_monitor_service] = lambda: self.ops_monitor_service
        set_server_error_recorder(server_error_recorder(self.ops_monitor_service))
        app.dependency_overrides[deps.get_discord_name_service] = lambda: self.discord_name_service
        app.dependency_overrides[deps.get_ticket_category_service] = lambda: self.ticket_category_service
        app.dependency_overrides[deps.get_ticket_message_service] = lambda: self.ticket_message_service
        app.dependency_overrides[deps.get_ticket_attachment_service] = lambda: self.ticket_attachment_service


__all__ = ["TicketSystemModule", "TICKET_PERMISSION_CATALOG"]
