import { useState } from "react";
import { Link } from "react-router-dom";
import { FULFILLMENT_STATUSES, PAYMENT_STATUSES } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { Pagination } from "../components/Pagination";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad, useOrgMembers } from "../work/workUtils";
import { OrderForm } from "./OrderForm";
import { FULFILLMENT_LABELS, PAYMENT_LABELS, formatMoney } from "./orderLabels";
import { T, tr } from "../i18n/I18n";

export function OrdersPage() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const members = useOrgMembers(orgId);
  const [page, setPage] = useState(1);
  const [payment, setPayment] = useState("");
  const [fulfillment, setFulfillment] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const { value, error, isLoading, reload } = useLoad(
    () => api.work.listOrders(orgId, { page, payment_status: payment, fulfillment_status: fulfillment }),
    [orgId, page, payment, fulfillment],
    "Failed to load orders.",
  );

  return (
    <div>
      <div className={styles.header}>
        <h1><T>Orders</T></h1>
        <span className={styles.muted}><T>What customers bought. Payments are recorded here, never charged.</T></span>
      </div>
      {actionError && <ErrorState message={actionError} />}
      <OrderForm
        members={members}
        busy={busy}
        onSubmit={async (input) => {
          setBusy(true);
          setActionError(null);
          try {
            await api.work.createOrder(orgId, input);
            setPage(1);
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
      <div className={styles.form}>
        <label>
          <T>Payment</T>
          <select value={payment} onChange={(e) => { setPayment(e.target.value); setPage(1); }}>
            <option value="">{tr("All")}</option>
            {PAYMENT_STATUSES.map((s) => (
              <option key={s} value={s}>{tr(PAYMENT_LABELS[s])}</option>
            ))}
          </select>
        </label>
        <label>
          <T>Delivery</T>
          <select value={fulfillment} onChange={(e) => { setFulfillment(e.target.value); setPage(1); }}>
            <option value="">{tr("All")}</option>
            {FULFILLMENT_STATUSES.map((s) => (
              <option key={s} value={s}>{tr(FULFILLMENT_LABELS[s])}</option>
            ))}
          </select>
        </label>
      </div>
      {isLoading && !value && <LoadingState label="Loading orders…" />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {value && value.data.length === 0 && <EmptyState message="No orders yet." />}
      {value && value.data.length > 0 && (
        <>
          <table className={styles.table} aria-label="Orders">
            <thead>
              <tr>
                <th>#</th>
                <th><T>Product or service</T></th>
                <th><T>Price</T></th>
                <th><T>Payment</T></th>
                <th><T>Delivery</T></th>
                <th><T>Handled by</T></th>
                <th><T>Ticket</T></th>
              </tr>
            </thead>
            <tbody>
              {value.data.map((o) => (
                <tr key={o.id}>
                  <td>{o.order_number}</td>
                  <td>
                    <Link to={`/orders/${o.id}`}>{o.title}</Link>
                  </td>
                  <td>{formatMoney(o.amount, o.currency)}</td>
                  <td>{tr(PAYMENT_LABELS[o.payment_status])}</td>
                  <td>{tr(FULFILLMENT_LABELS[o.fulfillment_status])}</td>
                  <td>{o.assignee_user_id ? memberName(members, o.assignee_user_id) : "—"}</td>
                  <td>{o.ticket_id ? <Link to={`/tickets/${o.ticket_id}`}><T>Open ticket</T></Link> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <Pagination page={page} totalPages={value.total_pages} total={value.total} onPageChange={setPage} />
        </>
      )}
    </div>
  );
}
