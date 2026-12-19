import { useState, type FormEvent } from "react";
import {
  ApiRequestError,
  TICKET_PRIORITIES,
  type TicketDetail,
  type TicketPriority,
  type UserProfile,
} from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { PriorityBadge } from "../components/PriorityBadge";
import { PRIORITY_LABELS } from "../components/priorityLabels";
import { T, dateLocale, tr } from "../i18n/I18n";
import styles from "./TicketForms.module.css";

function failure(err: unknown, fallback: string): string {
  return err instanceof ApiRequestError ? err.message : fallback;
}

/** How urgent the ticket is. Read-only once it is closed. */
export function PriorityControl({
  orgId,
  ticket,
  onChange,
}: {
  orgId: string;
  ticket: TicketDetail;
  onChange: (ticket: TicketDetail) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (ticket.status === "closed") return <PriorityBadge priority={ticket.priority} />;

  async function change(priority: TicketPriority): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      onChange(await api.ticketDetail.setPriority(orgId, ticket.id, priority));
    } catch (err: unknown) {
      setError(failure(err, "Couldn't change the priority."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <select
        aria-label={tr("Priority")}
        value={ticket.priority ?? "normal"}
        disabled={busy}
        onChange={(event) => void change(event.target.value as TicketPriority)}
      >
        {TICKET_PRIORITIES.map((option) => (
          <option key={option} value={option}>{tr(PRIORITY_LABELS[option])}</option>
        ))}
      </select>
      {error && <p role="alert"><T>{error}</T></p>}
    </>
  );
}

/** Ask a teammate to look at this ticket, or see who it was escalated to and mark it handled. */
export function EscalationPanel({
  orgId,
  ticket,
  members,
  currentUserId,
  onChange,
}: {
  orgId: string;
  ticket: TicketDetail;
  members: UserProfile[];
  currentUserId: string | undefined;
  onChange: (ticket: TicketDetail) => void;
}) {
  const [to, setTo] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = (id: string | null | undefined) => {
    const member = members.find((m) => m.id === id);
    return member ? member.display_name || member.email : tr("A former member");
  };

  async function run(action: () => Promise<TicketDetail>, fallback: string): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      onChange(await action());
      setTo("");
      setReason("");
    } catch (err: unknown) {
      setError(failure(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  if (ticket.escalated_to_user_id) {
    return (
      <section className={styles.panel} aria-label={tr("Escalation")}>
        <h2><T>Escalation</T></h2>
        <p>
          <strong>{name(ticket.escalated_by_user_id)}</strong> <T>escalated this to</T>{" "}
          <strong>{ticket.escalated_to_user_id === currentUserId ? tr("you") : name(ticket.escalated_to_user_id)}</strong>
          {ticket.escalated_at && <> · {new Date(ticket.escalated_at).toLocaleString(dateLocale())}</>}
        </p>
        <blockquote>{ticket.escalation_reason}</blockquote>
        <button type="button" disabled={busy} aria-busy={busy}
          onClick={() => void run(() => api.ticketDetail.clearEscalation(orgId, ticket.id), "Couldn't update the escalation.")}>
          <T>Mark handled</T>
        </button>
        {error && <p role="alert"><T>{error}</T></p>}
      </section>
    );
  }
  if (ticket.status === "closed") return null;

  const others = members.filter((m) => m.id !== currentUserId);
  function submit(event: FormEvent): void {
    event.preventDefault();
    if (!to || !reason.trim()) return;
    void run(() => api.ticketDetail.escalate(orgId, ticket.id, to, reason.trim()), "Couldn't escalate this ticket.");
  }
  return (
    <form className={styles.form} onSubmit={submit} aria-label={tr("Escalate this ticket")}>
      <h2><T>Escalate</T></h2>
      <div className={styles.row}>
        <label>
          <T>To</T>
          <select value={to} onChange={(event) => setTo(event.target.value)} required>
            <option value="">{tr("Choose a teammate")}</option>
            {others.map((member) => (
              <option key={member.id} value={member.id}>{member.display_name || member.email}</option>
            ))}
          </select>
        </label>
        <label>
          <T>Why</T>
          <input value={reason} maxLength={500} onChange={(event) => setReason(event.target.value)} required />
        </label>
      </div>
      <button type="submit" disabled={busy || !to || !reason.trim()} aria-busy={busy}>
        <T>Escalate</T>
      </button>
      {error && <p role="alert"><T>{error}</T></p>}
    </form>
  );
}
