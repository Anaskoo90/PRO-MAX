import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { FULFILLMENT_STATUSES, PAYMENT_STATUSES, type Order, type OrderPatch } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, useLoad, useOrgMembers } from "../work/workUtils";
import { FULFILLMENT_LABELS, PAYMENT_LABELS, formatMoney } from "./orderLabels";

export function OrderPage() {
  const { orderId = "" } = useParams();
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const members = useOrgMembers(orgId);
  const { value: order, error, isLoading, reload, setValue } = useLoad(
    () => api.work.getOrder(orgId, orderId),
    [orgId, orderId],
    "Failed to load the order.",
  );
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [editing, setEditing] = useState<{ title: string; amount: string; notes: string } | null>(null);

  async function save(patch: OrderPatch) {
    setBusy(true);
    setActionError(null);
    try {
      setValue(await api.work.updateOrder(orgId, orderId, patch));
      return true;
    } catch (err) {
      setActionError(errorMessage(err, "Could not update the order."));
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (isLoading && !order) return <LoadingState label="Loading order…" />;
  if (error) {
    return /not found/i.test(error) ? (
      <div>
        <h1>Order not found</h1>
        <Link to="/orders">Back to orders</Link>
      </div>
    ) : (
      <ErrorState message={error} onRetry={reload} />
    );
  }
  if (!order) return null;
  const o: Order = order;

  function submitEdit(event: FormEvent) {
    event.preventDefault();
    if (!editing) return;
    void save({ title: editing.title.trim(), amount: editing.amount.trim(), notes: editing.notes }).then((ok) => {
      if (ok) setEditing(null);
    });
  }

  return (
    <div>
      <p>
        <Link to="/orders">← All orders</Link>
      </p>
      <div className={styles.header}>
        <h1>
          Order #{o.order_number}: {o.title}
        </h1>
        <strong>{formatMoney(o.amount, o.currency)}</strong>
      </div>
      {actionError && <ErrorState message={actionError} />}
      <div className={styles.grid2}>
        <section className={styles.section} aria-label="Status">
          <h2>Status</h2>
          <div className={styles.form}>
            <label>
              Payment
              <select
                aria-label="Payment"
                value={o.payment_status}
                disabled={busy}
                onChange={(e) => void save({ payment_status: e.target.value as Order["payment_status"] })}
              >
                {PAYMENT_STATUSES.map((s) => (
                  <option key={s} value={s}>{PAYMENT_LABELS[s]}</option>
                ))}
              </select>
            </label>
            <label>
              Delivery
              <select
                aria-label="Delivery"
                value={o.fulfillment_status}
                disabled={busy}
                onChange={(e) => void save({ fulfillment_status: e.target.value as Order["fulfillment_status"] })}
              >
                {FULFILLMENT_STATUSES.map((s) => (
                  <option key={s} value={s}>{FULFILLMENT_LABELS[s]}</option>
                ))}
              </select>
            </label>
            <label>
              Handled by
              <select
                aria-label="Handled by"
                value={o.assignee_user_id ?? ""}
                disabled={busy}
                onChange={(e) => void save({ assignee_user_id: e.target.value || null })}
              >
                <option value="">Nobody</option>
                {members.map((m) => (
                  <option key={m.id} value={m.id}>{m.display_name || m.email}</option>
                ))}
              </select>
            </label>
          </div>
          <p className={styles.muted}>Payments are only recorded here. GuildDesk never charges or moves money.</p>
        </section>
        <section className={styles.section} aria-label="Order details">
          <h2>Details</h2>
          {editing ? (
            <form className={styles.form} onSubmit={submitEdit} aria-label="Edit order">
              <label>
                Product or service
                <input value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} maxLength={200} />
              </label>
              <label>
                Price
                <input value={editing.amount} onChange={(e) => setEditing({ ...editing, amount: e.target.value })} size={10} />
              </label>
              <label>
                Notes
                <textarea value={editing.notes} onChange={(e) => setEditing({ ...editing, notes: e.target.value })} maxLength={2000} />
              </label>
              <button type="submit" disabled={busy}>Save order</button>
              <button type="button" className={styles.secondary} onClick={() => setEditing(null)}>Cancel</button>
            </form>
          ) : (
            <>
              <p>{o.notes || <span className={styles.muted}>No notes.</span>}</p>
              <p className={styles.muted}>
                {o.ticket_id ? <Link to={`/tickets/${o.ticket_id}`}>From a ticket</Link> : "Not linked to a ticket"}
                {o.customer_discord_user_id ? ` · customer Discord ID ${o.customer_discord_user_id}` : ""}
                {" · created "}
                {new Date(o.created_at).toLocaleString()}
              </p>
              <button
                type="button"
                className={styles.secondary}
                onClick={() => setEditing({ title: o.title, amount: o.amount, notes: o.notes })}
              >
                Edit order
              </button>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
