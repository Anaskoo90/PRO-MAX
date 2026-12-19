import { useState, type FormEvent } from "react";
import { ApiRequestError, type TicketMessage } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { T, tr } from "../i18n/I18n";
import styles from "./TicketForms.module.css";

/** Reply to the customer from the website: the bot posts it in the ticket's Discord channel. */
export function TicketReplyBox({
  orgId,
  ticketId,
  onSent,
}: {
  orgId: string;
  ticketId: string;
  onSent: (message: TicketMessage) => void;
}) {
  const [body, setBody] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!body.trim()) return;
    setSending(true);
    setError(null);
    try {
      onSent(await api.ticketDetail.reply(orgId, ticketId, body.trim()));
      setBody("");
    } catch (err: unknown) {
      setError(err instanceof ApiRequestError ? err.message : "Couldn't send your reply.");
    } finally {
      setSending(false);
    }
  }

  return (
    <form className={styles.form} onSubmit={(event) => void handleSubmit(event)} aria-label={tr("Reply to the customer")}>
      <label>
        <T>Reply to the customer</T>
        <textarea
          rows={3}
          maxLength={10000}
          value={body}
          onChange={(event) => setBody(event.target.value)}
          placeholder={tr("The bot posts this in the ticket's Discord channel, under your name.")}
        />
      </label>
      <button type="submit" className="primary" disabled={sending || !body.trim()} aria-busy={sending}>
        <T>Send reply</T>
      </button>
      {error && <p role="alert"><T>{error}</T></p>}
    </form>
  );
}

/** Where a website reply is on its way to Discord; "Send again" when it didn't get there. */
export function DeliveryStatus({
  orgId,
  message,
  onChange,
}: {
  orgId: string;
  message: TicketMessage;
  onChange: (message: TicketMessage) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!message.delivery_status) return null;
  if (message.delivery_status === "pending") return <span><T>Sending to Discord…</T></span>;
  if (message.delivery_status === "sent") return <span><T>Sent to Discord</T></span>;

  async function retry(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      onChange(await api.ticketDetail.retryDelivery(orgId, message.ticket_id, message.id));
    } catch (err: unknown) {
      setError(err instanceof ApiRequestError ? err.message : "Couldn't send it again.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <span role="status">
      <T>Not delivered to Discord</T>{" "}
      <button type="button" className="linkButton" disabled={busy} aria-busy={busy} onClick={() => void retry()}>
        <T>Send again</T>
      </button>
      {error && <span role="alert"> <T>{error}</T></span>}
    </span>
  );
}
