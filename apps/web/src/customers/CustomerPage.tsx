import { Link, useParams } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { PriorityBadge } from "../components/PriorityBadge";
import { StatusBadge } from "../components/StatusBadge";
import styles from "../pages/Work.module.css";
import cards from "./CustomerPage.module.css";
import { useLoad } from "../work/workUtils";
import { FULFILLMENT_LABELS, PAYMENT_LABELS, formatMoney } from "../orders/orderLabels";
import { T, dateLocale, tr } from "../i18n/I18n";
import { customerName, paidText } from "./customerText";

/** One customer: totals, their tickets and their orders. */
export function CustomerPage() {
  const { discordUserId = "" } = useParams();
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const customer = useLoad(
    async () => {
      try {
        return await api.work.getCustomer(orgId, discordUserId);
      } catch (err) {
        if (err instanceof ApiRequestError && err.status === 404) return null; // nothing from them here
        throw err;
      }
    },
    [orgId, discordUserId],
    "Failed to load the customer.",
  );
  const tickets = useLoad(
    () => api.tickets.search(orgId, { opener_discord_user_id: discordUserId, page_size: 50, sort: "-created_at" }),
    [orgId, discordUserId],
    "Failed to load tickets.",
  );
  const orders = useLoad(
    () => api.work.listOrders(orgId, { customer_discord_user_id: discordUserId, page_size: 50 }),
    [orgId, discordUserId],
    "Failed to load orders.",
  );

  const missing = !customer.isLoading && !customer.error && customer.value === null;
  if (missing) {
    return (
      <div>
        <p><Link to="/customers">← <T>All customers</T></Link></p>
        <h1><T>Customer not found</T></h1>
      </div>
    );
  }
  const c = customer.value;
  return (
    <div>
      <p><Link to="/customers">← <T>All customers</T></Link></p>
      {customer.isLoading && !c && <LoadingState label="Loading the customer…" />}
      {customer.error && <ErrorState message={customer.error} onRetry={customer.reload} />}
      {c && (
        <>
          <div className={styles.header}>
            <h1>{customerName(c)}</h1>
            <span className={styles.muted}><T>Discord ID</T> {c.discord_user_id}</span>
          </div>
          <div className={cards.stats} role="group" aria-label={tr("Customer totals")}>
            <div className={cards.stat}>
              <span className={cards.value}>{c.tickets}</span>
              <span><T>Tickets</T> · {c.open_tickets} <T>open</T></span>
            </div>
            <div className={cards.stat}>
              <span className={cards.value}>{c.orders}</span>
              <span><T>Orders</T></span>
            </div>
            <div className={cards.stat}>
              <span className={cards.value}>{paidText(c.paid)}</span>
              <span><T>Paid</T></span>
            </div>
            <div className={cards.stat}>
              <span className={cards.value}>
                {c.first_seen_at ? new Date(c.first_seen_at).toLocaleDateString(dateLocale()) : "—"}
              </span>
              <span><T>Customer since</T></span>
            </div>
          </div>
        </>
      )}

      <h2><T>Tickets</T></h2>
      {tickets.error && <ErrorState message={tickets.error} onRetry={tickets.reload} />}
      {tickets.value && tickets.value.data.length === 0 && <EmptyState message="No tickets from this customer." />}
      {tickets.value && tickets.value.data.length > 0 && (
        <table className={styles.table} aria-label={tr("Customer tickets")}>
          <thead>
            <tr><th>#</th><th><T>Title</T></th><th><T>Status</T></th><th><T>Priority</T></th><th><T>Opened</T></th></tr>
          </thead>
          <tbody>
            {tickets.value.data.map((t) => (
              <tr key={t.id}>
                <td>{t.ticket_number}</td>
                <td><Link to={`/tickets/${t.id}`}>{t.title}</Link></td>
                <td><StatusBadge status={t.status} /></td>
                <td><PriorityBadge priority={t.priority ?? "normal"} /></td>
                <td>{new Date(t.created_at).toLocaleDateString(dateLocale())}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2><T>Orders</T></h2>
      {orders.error && <ErrorState message={orders.error} onRetry={orders.reload} />}
      {orders.value && orders.value.data.length === 0 && <EmptyState message="No orders from this customer." />}
      {orders.value && orders.value.data.length > 0 && (
        <table className={styles.table} aria-label={tr("Customer orders")}>
          <thead>
            <tr><th>#</th><th><T>Product or service</T></th><th><T>Price</T></th><th><T>Payment</T></th><th><T>Delivery</T></th></tr>
          </thead>
          <tbody>
            {orders.value.data.map((o) => (
              <tr key={o.id}>
                <td>{o.order_number}</td>
                <td><Link to={`/orders/${o.id}`}>{o.title}</Link></td>
                <td>{formatMoney(o.amount, o.currency)}</td>
                <td>{tr(PAYMENT_LABELS[o.payment_status])}</td>
                <td>{tr(FULFILLMENT_LABELS[o.fulfillment_status])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
