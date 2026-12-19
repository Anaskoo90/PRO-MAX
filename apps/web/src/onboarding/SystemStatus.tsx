import { useEffect, useState } from "react";
import { ApiRequestError, type OpsStatus } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { T, dateLocale, tr } from "../i18n/I18n";

/** For managers: is the Discord bot alive, and are replies reaching Discord? Hidden for others. */
export function SystemStatus({ orgId }: { orgId: string }) {
  const [status, setStatus] = useState<OpsStatus | null>(null);
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      api.work
        .opsStatus(orgId)
        .then((found) => {
          if (!cancelled) setStatus(found);
        })
        .catch((err: unknown) => {
          if (!cancelled && err instanceof ApiRequestError && err.status === 403) setHidden(true);
        });
    void load();
    const timer = window.setInterval(() => void load(), 60_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [orgId]);

  if (hidden || !status) return null;
  const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString(dateLocale()) : "—");
  const bot =
    status.bot_ok === null ? tr("Not connected yet") : status.bot_ok ? tr("Working") : tr("Not responding");
  const problem = status.bot_ok === false || Object.keys(status.open_alerts).length > 0;
  return (
    <section aria-label={tr("System status")} role={problem ? "alert" : undefined}>
      <h2><T>System status</T></h2>
      <ul>
        <li>
          <T>Discord bot</T>: <strong>{bot}</strong>
          {status.bot_last_seen_at && <> · {tr("last seen")} {when(status.bot_last_seen_at)}</>}
        </li>
        <li>
          <T>Replies waiting for Discord</T>: {status.replies_waiting}
          {status.oldest_waiting_since && <> · {tr("oldest since")} {when(status.oldest_waiting_since)}</>}
        </li>
        <li>
          <T>Replies that failed (last 24 hours)</T>: {status.replies_failed_last_day}
        </li>
        <li>
          <T>Server errors (last 24 hours)</T>: {status.server_errors_last_day ?? 0}
          {status.open_alerts.server_errors && <> · <strong><T>happening now</T></strong></>}
        </li>
      </ul>
      {problem && <p><T>Owners and admins are told by email and in Notifications when this happens, and when it clears.</T></p>}
    </section>
  );
}
