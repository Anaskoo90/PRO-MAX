import { useState, type FormEvent } from "react";
import type { OrderInput, UserProfile } from "@guilddesk/api-client";
import styles from "../pages/Work.module.css";

const CURRENCIES = ["USD", "EGP", "SAR", "AED", "EUR"];

/** New order: product or service, price, currency, who handles it, notes. */
export function OrderForm(props: {
  members: UserProfile[];
  busy: boolean;
  onSubmit: (input: OrderInput) => Promise<boolean>;
  label?: string;
}) {
  const [title, setTitle] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [assignee, setAssignee] = useState("");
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
        Product or service
        <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} />
      </label>
      <label>
        Price
        <input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" placeholder="25.00" size={10} />
      </label>
      <label>
        Currency
        <select value={currency} onChange={(e) => setCurrency(e.target.value)}>
          {CURRENCIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
      </label>
      <label>
        Handled by
        <select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
          <option value="">Nobody yet</option>
          {props.members.map((m) => (
            <option key={m.id} value={m.id}>
              {m.display_name || m.email}
            </option>
          ))}
        </select>
      </label>
      <label>
        Notes
        <input value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={2000} />
      </label>
      <button type="submit" disabled={props.busy || !title.trim() || !validAmount}>
        Add order
      </button>
      {amount && !validAmount && (
        <span className={styles.muted} role="alert">
          Use a number with up to two decimals, like 25 or 25.50.
        </span>
      )}
    </form>
  );
}
