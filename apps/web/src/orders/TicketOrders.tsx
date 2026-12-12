import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/apiClient";
import { ErrorState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, useLoad, useOrgMembers } from "../work/workUtils";
import { OrderForm } from "./OrderForm";
import { FULFILLMENT_LABELS, PAYMENT_LABELS, formatMoney } from "./orderLabels";

/** The orders a ticket produced, and a form to add one for this ticket's customer. */
export function TicketOrders({ orgId, ticketId }: { orgId: string; ticketId: string }) {
  const members = useOrgMembers(orgId);
  const { value, error, reload } = useLoad(
    () => api.work.listOrders(orgId, { ticket_id: ticketId }),
    [orgId, ticketId],
    "Failed to load this ticket's orders.",
  );
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  return (
    <section aria-label="Orders for this ticket">
      <h2>Orders</h2>
      {error && <ErrorState message={error} onRetry={reload} />}
      {actionError && <ErrorState message={actionError} />}
      {value && value.data.length === 0 && <p className={styles.muted}>No orders from this ticket yet.</p>}
      {value && value.data.length > 0 && (
        <ul className={styles.list}>
          {value.data.map((o) => (
            <li key={o.id}>
              <Link to={`/orders/${o.id}`}>
                #{o.order_number} {o.title}
              </Link>
              <span>
                {formatMoney(o.amount, o.currency)} · {PAYMENT_LABELS[o.payment_status]} · {FULFILLMENT_LABELS[o.fulfillment_status]}
              </span>
            </li>
          ))}
        </ul>
      )}
      <OrderForm
        label="Create order for this ticket"
        members={members}
        busy={busy}
        onSubmit={async (input) => {
          setBusy(true);
          setActionError(null);
          try {
            await api.work.createOrder(orgId, { ...input, ticket_id: ticketId });
            reload();
            return true;
          } catch (err) {
            setActionError(errorMessage(err, "Could not create the order."));
            return false;
          } finally {
            setBusy(false);
          }
        }}
      />
    </section>
  );
}
