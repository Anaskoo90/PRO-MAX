import type { TicketPriority, TicketTimelineEntry } from "@guilddesk/api-client";
import { PRIORITY_LABELS } from "../components/priorityLabels";
import { tr } from "../i18n/I18n";

export type Name = (discordUserId: string | null, userId: string | null) => string;

const PLAIN: Record<string, string> = {
  ticket_created: "Opened",
  ticket_unclaimed: "Unclaimed",
  ticket_resolved: "Marked resolved",
  ticket_closed: "Closed",
  ticket_escalation_cleared: "Escalation handled",
};

const ORDER_STATUS: Record<string, string> = {
  pending: "payment pending",
  received: "paid",
  refunded: "refunded",
  new: "not started",
  in_progress: "in progress",
  delivered: "delivered",
  cancelled: "cancelled",
};

/** A readable sentence for one entry (without who did it). */
export function describeEntry(entry: TicketTimelineEntry, name: Name): string {
  const d = entry.details as Record<string, string | number | boolean | string[] | undefined>;
  const str = (key: string) => (typeof d[key] === "string" ? (d[key] as string) : null);
  if (PLAIN[entry.action]) return tr(PLAIN[entry.action]);
  switch (entry.action) {
    case "ticket_claimed":
      return `${tr("Claimed by")} ${name(str("claimed_by_discord_user_id"), null)}`;
    case "ticket_transferred":
      return `${tr("Transferred to")} ${name(str("claimed_by_discord_user_id"), null)}`;
    case "ticket_handed_over":
      return `${tr("Handed over to")} ${name(null, str("to_user_id"))} (${tr("shift ended")})`;
    case "ticket_auto_assigned":
      return `${tr("Given to")} ${name(null, str("to_user_id"))} (${tr("on shift")})`;
    case "ticket_reopened":
      return d.was_closed ? tr("Reopened after it was closed") : tr("Reopened");
    case "ticket_priority_changed": {
      const label = (p: string | null) => tr(PRIORITY_LABELS[(p ?? "normal") as TicketPriority] ?? p ?? "");
      return `${tr("Priority")}: ${label(str("from"))} → ${label(str("to"))}`;
    }
    case "ticket_escalated":
      return `${tr("Escalated to")} ${name(null, str("escalated_to_user_id"))}`;
    case "order_created":
      return `${tr("Order")} #${d.order_number} ${tr("created")}`;
    case "order_updated": {
      const changed = Array.isArray(d.changed) ? d.changed : [];
      const parts = [
        changed.includes("payment_status") ? tr(ORDER_STATUS[str("payment_status") ?? ""] ?? "") : null,
        changed.includes("fulfillment_status") ? tr(ORDER_STATUS[str("fulfillment_status") ?? ""] ?? "") : null,
      ].filter(Boolean);
      return `${tr("Order")} #${d.order_number} ${parts.length ? parts.join(", ") : tr("updated")}`;
    }
    default:
      return entry.action;
  }
}

