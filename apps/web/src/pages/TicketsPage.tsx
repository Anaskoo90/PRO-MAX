import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiRequestError, TICKET_PRIORITIES, type TicketListItem, type TicketPriority } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { Pagination } from "../components/Pagination";
import { StatusBadge } from "../components/StatusBadge";
import { PriorityBadge } from "../components/PriorityBadge";
import { PRIORITY_LABELS } from "../components/priorityLabels";
import styles from "./TicketsPage.module.css";
import { T, dateLocale, tr } from "../i18n/I18n";

const PAGE_SIZE = 20;

const STATUS_OPTIONS = ["all", "open", "claimed", "resolved", "closed"] as const;
type StatusFilter = (typeof STATUS_OPTIONS)[number];

const SORT_OPTIONS: { label: string; value: string }[] = [
  { label: "Newest first", value: "-created_at" },
  { label: "Most urgent first", value: "-priority,-created_at" },
  { label: "Oldest first", value: "created_at" },
  { label: "Ticket # (ascending)", value: "ticket_number" },
  { label: "Ticket # (descending)", value: "-ticket_number" },
];

export function TicketsPage() {
  const { user } = useAuth();
  const orgId = user?.org_id;
  const [tickets, setTickets] = useState<TicketListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState<StatusFilter>("all");
  const [sort, setSort] = useState(SORT_OPTIONS[0].value);
  const [priority, setPriority] = useState<TicketPriority | "all">("all");
  const [escalatedToMe, setEscalatedToMe] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [names, setNames] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!orgId) return;
    let cancelled = false;
    setIsLoading(true);
    setError(null);

    api.tickets
      .search(orgId, {
        page,
        page_size: PAGE_SIZE,
        status: status === "all" ? undefined : status,
        priority: priority === "all" ? undefined : priority,
        escalated_to_me: escalatedToMe || undefined,
        sort,
      })
      .then((result) => {
        if (cancelled) return;
        setTickets(result.data);
        setTotal(result.total);
        setTotalPages(result.total_pages);
        const ids = result.data
          .map((t) => t.claimed_by_discord_user_id)
          .filter((id): id is string => Boolean(id));
        // Names are a nicety: without them the column shows the Discord IDs.
        if (ids.length > 0) {
          // A linked Discord account shows its GuildDesk member's name; otherwise the Discord name.
          Promise.all([
            api.ticketDetail.discordNames(orgId, ids).catch(() => ({}) as Record<string, string>),
            api.discord.listMemberLinks(orgId).catch(() => []),
            api.organizations.searchMembers(orgId, { page_size: 100, status: "active" }).catch(() => null),
          ]).then(([found, links, members]) => {
            if (cancelled) return;
            const byId = new Map((members?.data ?? []).map((m) => [m.id, m.display_name || m.email]));
            const merged: Record<string, string> = { ...found };
            for (const link of links) {
              const name = byId.get(link.user_id);
              if (name) merged[link.discord_user_id] = name;
            }
            setNames(merged);
          });
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof ApiRequestError ? err.message : "Failed to load tickets.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [orgId, page, status, sort, priority, escalatedToMe, reloadToken]);

  function handleStatusChange(next: StatusFilter): void {
    setStatus(next);
    setPage(1);
  }

  function handleSortChange(next: string): void {
    setSort(next);
    setPage(1);
  }

  return (
    <div>
      <h1><T>Tickets</T></h1>
      <div className={styles.toolbar}>
        <label className={styles.filterField}>
          <T>Status</T>
          <select value={status} onChange={(event) => handleStatusChange(event.target.value as StatusFilter)}>
            {STATUS_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option === "all" ? "All" : option[0].toUpperCase() + option.slice(1)}
              </option>
            ))}
          </select>
        </label>
        <label className={styles.filterField}>
          <T>Priority</T>
          <select
            value={priority}
            onChange={(event) => {
              setPriority(event.target.value as TicketPriority | "all");
              setPage(1);
            }}
          >
            <option value="all">{tr("All")}</option>
            {TICKET_PRIORITIES.map((option) => (
              <option key={option} value={option}>{tr(PRIORITY_LABELS[option])}</option>
            ))}
          </select>
        </label>
        <label className={styles.filterField}>
          <input
            type="checkbox"
            checked={escalatedToMe}
            onChange={(event) => {
              setEscalatedToMe(event.target.checked);
              setPage(1);
            }}
          />
          <T>Escalated to me</T>
        </label>
        <label className={styles.filterField}>
          <T>Sort by</T>
          <select value={sort} onChange={(event) => handleSortChange(event.target.value)}>
            {SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <ErrorState message={error} onRetry={() => setReloadToken((n) => n + 1)} />}

      {isLoading ? (
        <LoadingState label="Loading tickets…" />
      ) : tickets.length === 0 ? (
        <EmptyState message="No tickets match these filters." />
      ) : (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>#</th>
              <th><T>Title</T></th>
              <th><T>Status</T></th>
              <th><T>Priority</T></th>
              <th><T>Claimed by</T></th>
              <th><T>Created</T></th>
            </tr>
          </thead>
          <tbody>
            {tickets.map((ticket) => (
              <tr key={ticket.id}>
                <td>{ticket.ticket_number}</td>
                <td>
                  <Link to={`/tickets/${ticket.id}`}>{ticket.title}</Link>
                </td>
                <td>
                  <StatusBadge status={ticket.status} />
                  {ticket.escalated_to_user_id && (
                    <span title={tr("Escalated")} aria-label={tr("Escalated")}> ⚑</span>
                  )}
                </td>
                <td>
                  <PriorityBadge priority={ticket.priority} />
                </td>
                <td>
                  {ticket.claimed_by_discord_user_id
                    ? (names[ticket.claimed_by_discord_user_id] ?? ticket.claimed_by_discord_user_id)
                    : "—"}
                </td>
                <td>{new Date(ticket.created_at).toLocaleString(dateLocale())}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <Pagination page={page} totalPages={totalPages} total={total} onPageChange={setPage} />
    </div>
  );
}
