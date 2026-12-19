import type { Customer } from "@guilddesk/api-client";
import { formatMoney } from "../orders/orderLabels";
import { tr } from "../i18n/I18n";

/** The name the bot last saw, or "Discord user <id>". */
export function customerName(customer: Pick<Customer, "display_name" | "discord_user_id">): string {
  return customer.display_name || `${tr("Discord user")} ${customer.discord_user_id}`;
}

/** Net paid per currency, e.g. "85.00 EGP · 20.00 USD", or "—". */
export function paidText(paid: Record<string, string>): string {
  const parts = Object.entries(paid).map(([currency, amount]) => formatMoney(amount, currency));
  return parts.length ? parts.join(" · ") : "—";
}
