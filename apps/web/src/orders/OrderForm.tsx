import { useEffect, useState, type FormEvent } from "react";
import type { OrderInput, UserProfile } from "@guilddesk/api-client";
import styles from "../pages/Work.module.css";
import { T, tr } from "../i18n/I18n";

const CURRENCIES = ["USD", "EGP", "SAR", "AED", "EUR"];

/** New order: product or service, price, currency, who handles it, notes. */
export function OrderForm(props: {
  members: UserProfile[];
  busy: boolean;
  onSubmit: (input: OrderInput) => Promise<boolean>;
  label?: string;
  /** Pre-selects "Handled by" (e.g. whoever holds the ticket) until the person picks someone. */
  defaultAssigneeUserId?: string | null;
}) {
  const [title, setTitle] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [assignee, setAssignee] = useState(props.defaultAssigneeUserId ?? "");
  const [touched, setTouched] = useState(false);
  useEffect(() => {
    if (!touched && props.defaultAssigneeUserId) setAssignee(props.defaultAssigneeUserId);
  }, [props.defaultAssigneeUserId, touched]);
  const [notes, setNotes] = useState("");
  const validAmount = /^\d{1,8}(\.\d{1,2})?$/.test(amount.trim());

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!title.trim() || !validAmount) return;
    const ok = await props.onSubmit({
      title: title.trim(),
      amount: amount.trim(),
      currency,
      assignee_user_id: assignee || null,
      notes: notes.trim(),
    });
    if (ok) {
      setTitle("");
      setAmount("");
      setNotes("");
      setAssignee("");
    }
  }

  return (
    <form className={styles.form} onSubmit={submit} aria-label={props.label ?? "Create order"}>
      <label>
        <T>Product or service</T>
        <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} />
      </label>
      <label>
        <T>Price</T>
        <input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" placeholder="25.00" size={10} />
      </label>
      <label>
        <T>Currency</T>
        <select value={currency} onChange={(e) => setCurrency(e.target.value)}>
          {CURRENCIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
      </label>
      <label>
        <T>Handled by</T>
        <select
          value={assignee}
          onChange={(e) => {
            setTouched(true);
            setAssignee(e.target.value);
          }}
        >
          <option value="">{tr("Nobody yet")}</option>
          {props.members.map((m) => (
            <option key={m.id} value={m.id}>
              {m.display_name || m.email}
            </option>
          ))}
        </select>
      </label>
      <label>
        <T>Notes</T>
        <input value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={2000} />
      </label>
      <button type="submit" aria-busy={props.busy || undefined} disabled={props.busy || !title.trim() || !validAmount}>
        <T>Add order</T>
      </button>
      {amount && !validAmount && (
        <span className={styles.muted} role="alert">
          <T>Use a number with up to two decimals, like 25 or 25.50.</T>
        </span>
      )}
    </form>
  );
}
