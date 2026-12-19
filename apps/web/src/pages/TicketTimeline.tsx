import { useEffect, useState } from "react";
import type { TicketTimelineEntry } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { T, dateLocale, tr } from "../i18n/I18n";
import { describeEntry, type Name } from "./timelineText";

/** What happened to this ticket and its orders, oldest first. Reloads when `version` changes. */
export function TicketTimeline({
  orgId,
  ticketId,
  name,
  version,
}: {
  orgId: string;
  ticketId: string;
  name: Name;
  version: unknown;
}) {
  const [entries, setEntries] = useState<TicketTimelineEntry[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api.ticketDetail
      .timeline(orgId, ticketId)
      .then((found) => {
        if (!cancelled) {
          setEntries(found);
          setFailed(false);
        }
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [orgId, ticketId, version]);

  return (
    <section aria-label={tr("Activity")}>
      <h2><T>Activity</T></h2>
      {failed ? (
        <p><T>Couldn't load this ticket's activity.</T></p>
      ) : entries === null ? null : entries.length === 0 ? (
        <p><T>Nothing yet.</T></p>
      ) : (
        <ol aria-label={tr("Activity")}>
          {entries.map((entry, index) => (
            <li key={`${entry.occurred_at}-${index}`}>
              <time dateTime={entry.occurred_at}>{new Date(entry.occurred_at).toLocaleString(dateLocale())}</time>{" "}
              {describeEntry(entry, name)}
              <span>
                {" · "}
                {entry.actor_user_id ? name(null, entry.actor_user_id) : tr("in Discord")}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
