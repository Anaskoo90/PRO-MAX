import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { FULFILLMENT_STATUSES, PAYMENT_STATUSES, type Order, type OrderPatch } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, useLoad, useOrgMembers } from "../work/workUtils";
import { FULFILLMENT_LABELS, PAYMENT_LABELS, formatMoney } from "./orderLabels";
import { T, dateLocale, tr } from "../i18n/I18n";
import { LinkedTasks } from "../work/TaskLinks";
import { OrderPayments } from "./OrderPayments";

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
        <h1><T>Order not found</T></h1>
        <Link to="/orders"><T>Back to orders</T></Link>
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
        <Link to="/orders"><T>← All orders</T></Link>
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
          <h2><T>Status</T></h2>
          <div className={styles.form}>
            <label>
              <T>Payment</T>
              <select
                aria-label="Payment"
                value={o.payment_status}
                disabled={busy}
                onChange={(e) => void save({ payment_status: e.target.value as Order["payment_status"] })}
              >
                {o.payment_status === "partially_paid" && (
                  <option value="partially_paid" disabled>{tr(PAYMENT_LABELS.partially_paid)}</option>
                )}
                {PAYMENT_STATUSES.map((s) => (
                  <option key={s} value={s}>{tr(PAYMENT_LABELS[s])}</option>
                ))}
              </select>
            </label>
            <label>
              <T>Delivery</T>
              <select
                aria-label="Delivery"
                value={o.fulfillment_status}
                disabled={busy}
                onChange={(e) => void save({ fulfillment_status: e.target.value as Order["fulfillment_status"] })}
              >
                {FULFILLMENT_STATUSES.map((s) => (
                  <option key={s} value={s}>{tr(FULFILLMENT_LABELS[s])}</option>
                ))}
              </select>
            </label>
            <label>
              <T>Handled by</T>
              <select
                aria-label="Handled by"
                value={o.assignee_user_id ?? ""}
                disabled={busy}
                onChange={(e) => void save({ assignee_user_id: e.target.value || null })}
              >
                <option value="">{tr("Nobody")}</option>
                {members.map((m) => (
                  <option key={m.id} value={m.id}>{m.display_name || m.email}</option>
                ))}
              </select>
            </label>
          </div>
          <p className={styles.muted}><T>Payments are only recorded here. GuildDesk never charges or moves money.</T></p>
          {o.commission_amount && o.commission_user_id && (
            <p aria-label="Recorded commission">
              {tr("Commission")}: {formatMoney(o.commission_amount, o.commission_currency ?? o.currency)} ·{" "}
              {members.find((m) => m.id === o.commission_user_id)?.display_name ?? ""}
            </p>
          )}
        </section>
        <section className={styles.section} aria-label="Order details">
          <h2><T>Details</T></h2>
          {editing ? (
            <form className={styles.form} onSubmit={submitEdit} aria-label="Edit order">
              <label>
                <T>Product or service</T>
                <input value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} maxLength={200} />
              </label>
              <label>
                <T>Price</T>
                <input value={editing.amount} onChange={(e) => setEditing({ ...editing, amount: e.target.value })} size={10} />
              </label>
              <label>
                <T>Notes</T>
                <textarea value={editing.notes} onChange={(e) => setEditing({ ...editing, notes: e.target.value })} maxLength={2000} />
              </label>
              <button type="submit" aria-busy={busy || undefined} disabled={busy}><T>Save order</T></button>
              <button type="button" className={styles.secondary} onClick={() => setEditing(null)}><T>Cancel</T></button>
            </form>
          ) : (
            <>
              <p>{o.notes || <span className={styles.muted}><T>No notes.</T></span>}</p>
              <p className={styles.muted}>
                {o.ticket_id ? <Link to={`/tickets/${o.ticket_id}`}><T>From a ticket</T></Link> : tr("Not linked to a ticket")}
                {o.customer_discord_user_id && (
                  <> · <Link to={`/customers/${o.customer_discord_user_id}`}><T>Customer</T></Link></>
                )}
                {" · "}<T>created</T>{" "}
                {new Date(o.created_at).toLocaleString(dateLocale())}
              </p>
              <button
                type="button"
                className={styles.secondary}
                onClick={() => setEditing({ title: o.title, amount: o.amount, notes: o.notes })}
              >
                <T>Edit order</T>
              </button>
            </>
          )}
        </section>
      </div>
      <OrderPayments orgId={orgId} order={o} members={members} onOrderChange={setValue} />
      <LinkedTasks kind="order" targetId={o.id} />
    </div>
  );
}
