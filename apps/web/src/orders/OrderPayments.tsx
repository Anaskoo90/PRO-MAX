import { useEffect, useState, type FormEvent } from "react";
import {
  PAYMENT_METHODS,
  type Order,
  type OrderPayment,
  type PaymentKind,
  type PaymentMethod,
  type UserProfile,
} from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import styles from "../pages/Work.module.css";
import { errorMessage } from "../work/workUtils";
import { METHOD_LABELS, formatMoney } from "./orderLabels";
import { T, dateLocale, tr } from "../i18n/I18n";

const MONEY = /^\d{1,8}(\.\d{1,2})?$/;

function minus(a: string, b: string): string {
  const cents = Math.round(parseFloat(a) * 100) - Math.round(parseFloat(b) * 100);
  return (Math.max(cents, 0) / 100).toFixed(2);
}

/** The order's payments ledger: what was paid and refunded, how, and the commission it moved. */
export function OrderPayments({
  orgId,
  order,
  members,
  onOrderChange,
}: {
  orgId: string;
  order: Order;
  members: UserProfile[];
  onOrderChange: (order: Order) => void;
}) {
  const [entries, setEntries] = useState<OrderPayment[]>([]);
  const [kind, setKind] = useState<PaymentKind>("payment");
  const [amount, setAmount] = useState("");
  const [method, setMethod] = useState<PaymentMethod>("cash");
  const [reference, setReference] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const paid = order.amount_paid ?? "0.00";
  const left = minus(order.amount, paid);

  useEffect(() => {
    let cancelled = false;
    api.work
      .listOrderPayments(orgId, order.id)
      .then((found) => {
        if (!cancelled) setEntries(found);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
    // The ledger changes with the order (e.g. the quick status choice records entries).
  }, [orgId, order.id, order.updated_at]);

  async function run(action: () => Promise<{ order: Order; payment: OrderPayment }>) {
    setBusy(true);
    setError(null);
    try {
      const result = await action();
      onOrderChange(result.order);
      setEntries(await api.work.listOrderPayments(orgId, order.id));
      setAmount("");
      setReference("");
    } catch (err) {
      setError(errorMessage(err, "Couldn't record that."));
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!MONEY.test(amount.trim())) return;
    void run(() =>
      api.work.recordOrderPayment(orgId, order.id, {
        kind,
        amount: amount.trim(),
        method,
        reference: reference.trim() || null,
      }),
    );
  }

  const who = (id: string) => members.find((m) => m.id === id)?.display_name ?? "";
  return (
    <section className={styles.section} aria-label={tr("Payments")}>
      <h2><T>Payments</T></h2>
      <p aria-label={tr("Paid so far")}>
        {tr("Paid")} {formatMoney(paid, order.currency)} {tr("of")} {formatMoney(order.amount, order.currency)}
        {parseFloat(left) > 0 && <> · {tr("Left to pay")} {formatMoney(left, order.currency)}</>}
      </p>
      {entries.length > 0 && (
        <table className={styles.table} aria-label={tr("Payments ledger")}>
          <thead>
            <tr>
              <th><T>Date</T></th>
              <th><T>Type</T></th>
              <th><T>Amount</T></th>
              <th><T>Method</T></th>
              <th><T>Reference</T></th>
              <th><T>Commission</T></th>
              <th />
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.id} style={e.voided_at ? { textDecoration: "line-through", opacity: 0.6 } : undefined}>
                <td>{new Date(e.recorded_at).toLocaleString(dateLocale())}</td>
                <td>{e.kind === "refund" ? tr("Refund") : tr("Payment")}{e.voided_at ? ` (${tr("void")})` : ""}</td>
                <td>{formatMoney(e.amount, e.currency)}</td>
                <td>{tr(METHOD_LABELS[e.method] ?? e.method)}</td>
                <td>{e.reference ?? "—"}</td>
                <td>{e.commission_amount ? formatMoney(e.commission_amount, e.commission_currency ?? e.currency) : "—"}</td>
                <td>
                  {!e.voided_at && (
                    <button type="button" className={styles.secondary} disabled={busy}
                      title={`${tr("Recorded by")} ${who(e.recorded_by_user_id)}`}
                      onClick={() => void run(() => api.work.voidOrderPayment(orgId, order.id, e.id))}>
                      <T>Void</T>
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form className={styles.form} onSubmit={submit} aria-label={tr("Record a payment")}>
        <label>
          <T>Type</T>
          <select value={kind} onChange={(e) => setKind(e.target.value as PaymentKind)}>
            <option value="payment">{tr("Payment received")}</option>
            <option value="refund">{tr("Refund given")}</option>
          </select>
        </label>
        <label>
          <T>Amount</T>
          <input value={amount} inputMode="decimal" size={10}
            placeholder={kind === "payment" ? left : paid}
            onChange={(e) => setAmount(e.target.value)} />
        </label>
        <label>
          <T>Method</T>
          <select value={method} onChange={(e) => setMethod(e.target.value as PaymentMethod)}>
            {PAYMENT_METHODS.map((m) => (
              <option key={m} value={m}>{tr(METHOD_LABELS[m])}</option>
            ))}
          </select>
        </label>
        <label>
          <T>Reference</T>
          <input value={reference} maxLength={120} placeholder={tr("Transfer or receipt number (optional)")}
            onChange={(e) => setReference(e.target.value)} />
        </label>
        <button type="submit" disabled={busy || !MONEY.test(amount.trim())} aria-busy={busy || undefined}>
          {kind === "payment" ? <T>Record payment</T> : <T>Record refund</T>}
        </button>
      </form>
      {error && <p role="alert"><T>{error}</T></p>}
    </section>
  );
}
