import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import type { LinkedTask, TaskLinkKind } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { ErrorState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { T, tr } from "../i18n/I18n";
import { errorMessage, useLoad } from "./workUtils";

function targetPath(kind: TaskLinkKind, id: string): string {
  return kind === "order" ? `/orders/${id}` : `/tickets/${id}`;
}

/** On a task: the orders and tickets it is linked to, and a picker to add more. */
export function TaskLinks({ taskId, orgId, canManage }: { taskId: string; orgId: string; canManage: boolean }) {
  const { value: links, error, reload } = useLoad(
    () => api.work.listTaskLinks(taskId),
    [taskId],
    "Failed to load this task's links.",
  );
  const [kind, setKind] = useState<TaskLinkKind>("order");
  const [targetId, setTargetId] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const { value: choices } = useLoad(
    async () => {
      if (!canManage || !orgId) return [];
      if (kind === "order") {
        const page = await api.work.listOrders(orgId, { page_size: 100 });
        return page.data.map((o) => ({ id: o.id, label: `#${o.order_number} ${o.title}` }));
      }
      const page = await api.tickets.search(orgId, { sort: "-created_at", page_size: 100 });
      return page.data.map((t) => ({ id: t.id, label: `#${t.ticket_number} ${t.title}` }));
    },
    [kind, orgId, canManage],
    "Failed to load the list.",
  );

  async function run(action: () => Promise<unknown>, fallback: string) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reload();
    } catch (err) {
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!targetId) return;
    void run(async () => {
      await api.work.addTaskLink(taskId, kind, targetId);
      setTargetId("");
    }, "Could not add the link.");
  }

  const linkedIds = new Set((links ?? []).map((l) => `${l.kind}:${l.target_id}`));
  const available = (choices ?? []).filter((c) => !linkedIds.has(`${kind}:${c.id}`));

  return (
    <section className={styles.section} aria-label="Linked orders and tickets">
      <h2><T>Linked orders and tickets</T></h2>
      {error && <ErrorState message={error} onRetry={reload} />}
      {actionError && <ErrorState message={actionError} />}
      {links && links.length === 0 && <p className={styles.muted}><T>Not linked to any order or ticket yet.</T></p>}
      {links && links.length > 0 && (
        <ul className={styles.list}>
          {links.map((l) => (
            <li key={l.id}>
              <span>{tr(l.kind === "order" ? "Order" : "Ticket")}: </span>
              {l.title ? <Link to={targetPath(l.kind, l.target_id)}>{l.title}</Link> : <span>{tr("Not available")}</span>}
              {canManage && (
                <button className="danger"
                  type="button"
                  disabled={busy}
                  aria-label={`${tr("Remove link")} ${l.title ?? ""}`}
                  onClick={() => run(() => api.work.removeTaskLink(l.id), "Could not remove the link.")}
                >
                  <T>Remove</T>
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {canManage && (
        <form className={styles.form} onSubmit={submit} aria-label="Add a link">
          <label>
            <T>Link to</T>
            <select value={kind} onChange={(e) => { setKind(e.target.value as TaskLinkKind); setTargetId(""); }}>
              <option value="order">{tr("Order")}</option>
              <option value="ticket">{tr("Ticket")}</option>
            </select>
          </label>
          <label>
            <T>Which one</T>
            <select value={targetId} onChange={(e) => setTargetId(e.target.value)}>
              <option value="">{tr("Choose…")}</option>
              {available.map((c) => (
                <option key={c.id} value={c.id}>{c.label}</option>
              ))}
            </select>
          </label>
          <button type="submit" aria-busy={busy || undefined} disabled={busy || !targetId}>
            <T>Add link</T>
          </button>
        </form>
      )}
    </section>
  );
}

/** On an order or a ticket: the tasks linked to it. */
export function LinkedTasks({ kind, targetId }: { kind: TaskLinkKind; targetId: string }) {
  const { value, error, reload } = useLoad<LinkedTask[]>(
    () => api.work.listLinkedTasks(kind, targetId),
    [kind, targetId],
    "Failed to load the linked tasks.",
  );
  return (
    <section className={styles.section} aria-label="Linked tasks">
      <h2><T>Tasks</T></h2>
      {error && <ErrorState message={error} onRetry={reload} />}
      {value && value.length === 0 && (
        <p className={styles.muted}><T>No tasks linked yet. Link one from the task's page.</T></p>
      )}
      {value && value.length > 0 && (
        <ul className={styles.list}>
          {value.map((t) => (
            <li key={t.link_id}>
              <Link to={`/tasks/${t.task_id}`}>{t.title}</Link>
              <span>{tr(t.status)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
