import { useState } from "react";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, useLoad } from "./workUtils";
import { T, dateLocale } from "../i18n/I18n";

export function NotificationsPage() {
  const { value, error, isLoading, reload } = useLoad(
    // Every notification, email ones included: the API stores only a safe in-app text for
    // them (never the email body, which can carry a sign-in or verification link).
    async () => (await api.work.listNotifications()).data,
    [],
    "Failed to load notifications.",
  );
  const [actionError, setActionError] = useState<string | null>(null);

  async function run(action: () => Promise<unknown>) {
    setActionError(null);
    try {
      await action();
      reload();
      window.dispatchEvent(new Event("guilddesk:notifications-changed"));
    } catch (err) {
      setActionError(errorMessage(err, "Could not update notifications."));
    }
  }

  const unread = value?.filter((n) => !n.read_at).length ?? 0;
  return (
    <div>
      <div className={styles.header}>
        <h1><T>Notifications</T></h1>
        {unread > 0 && (
          <button type="button" className={styles.secondary} onClick={() => void run(() => api.work.markAllNotificationsRead())}>
            <T>Mark all as read</T>
          </button>
        )}
      </div>
      {actionError && <ErrorState message={actionError} />}
      {isLoading && !value && <LoadingState label="Loading notifications…" />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {value && value.length === 0 && <EmptyState message="No notifications." />}
      {value && value.length > 0 && (
        <ul className={styles.list} aria-label="Notifications">
          {value.map((n) => (
            <li key={n.id}>
              <span>
                {!n.read_at && <strong aria-label="Unread">● </strong>}
                <strong>{n.subject ?? "Notification"}</strong>
                {n.body && n.body !== n.subject ? ` — ${n.body}` : ""}
                <br />
                <span className={styles.muted}>{new Date(n.created_at).toLocaleString(dateLocale())}</span>
              </span>
              {!n.read_at && (
                <button type="button" className={styles.secondary} onClick={() => void run(() => api.work.markNotificationRead(n.id))}>
                  <T>Mark as read</T>
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
