"""
Shared FastAPI dependencies for the Ticket System presentation layer.

Every `get_*` function below is a placeholder resolved by composition.py
via `app.dependency_overrides` — routers depend on these functions, never
on a concrete service instance, so the presentation layer has no
construction-order dependency on composition.py.

Authentication is *not* reimplemented here:
- `get_current_user_claims` is imported directly from
  app.identity.presentation.deps, same reuse pattern every prior context
  has established.
- `require_bot_service_secret` is imported directly from
  app.discord_integration.presentation.bot_authentication — there is one
  bot process and one shared secret for every bot-facing endpoint across
  every bounded context, not a per-context secret, so this is reused as-is
  rather than reimplemented here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.ticket_system.application.discord_names import DiscordNameService

from app.discord_integration.presentation.bot_authentication import (
    require_bot_service_secret,  # noqa: F401
)
from app.identity.presentation.deps import (
    get_current_user_claims,  # noqa: F401  (re-exported for routers)
)
from app.ticket_system.application.ticket_attachments import TicketAttachmentService
from app.ticket_system.application.ticket_categories import TicketCategoryService
from app.ticket_system.application.ticket_lifecycle import TicketLifecycleService
from app.ticket_system.application.orders import OrderService
from app.ticket_system.application.commissions import CommissionService
from app.ticket_system.application.staffing import StaffingService
from app.ticket_system.application.ticket_messages import TicketMessageService
from app.ticket_system.application.triage import TicketTriageService
from app.ticket_system.application.customers import CustomerService
from app.ticket_system.application.reports import ReportService


def get_customer_service() -> CustomerService:
    raise NotImplementedError("CustomerService dependency not wired")


def get_report_service() -> ReportService:
    raise NotImplementedError("ReportService dependency not wired")
from app.ticket_system.application.timeline import TicketTimelineService


def get_ticket_timeline_service() -> TicketTimelineService:
    raise NotImplementedError("TicketTimelineService dependency not wired")


def get_ticket_triage_service() -> TicketTriageService:
    raise NotImplementedError("TicketTriageService dependency not wired")


def get_ticket_lifecycle_service() -> TicketLifecycleService:
    raise NotImplementedError("TicketLifecycleService dependency not wired")


def get_ticket_category_service() -> TicketCategoryService:
    raise NotImplementedError("TicketCategoryService dependency not wired")


def get_ticket_message_service() -> TicketMessageService:
    raise NotImplementedError("TicketMessageService dependency not wired")


def get_ticket_attachment_service() -> TicketAttachmentService:
    raise NotImplementedError("TicketAttachmentService dependency not wired")


def get_order_service() -> OrderService:
    raise NotImplementedError("OrderService dependency not wired")


def get_commission_service() -> CommissionService:
    raise NotImplementedError("CommissionService dependency not wired")


def get_ops_monitor_service():
    raise NotImplementedError("OpsMonitorService dependency not wired")


def get_distribution_service():
    raise NotImplementedError("DistributionService dependency not wired")


def get_staffing_service() -> StaffingService:
    raise NotImplementedError("StaffingService dependency not wired")


def get_discord_name_service() -> "DiscordNameService":
    raise NotImplementedError("DiscordNameService dependency not wired")
