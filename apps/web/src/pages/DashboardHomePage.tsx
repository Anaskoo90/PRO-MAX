import { useEffect, useState } from "react";
import { StatusBadge } from "../components/StatusBadge";
import { Link } from "react-router-dom";
import { ApiRequestError, type TicketListItem } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import styles from "./DashboardHomePage.module.css";
import { T, tr } from "../i18n/I18n";
import { GettingStarted } from "../onboarding/GettingStarted";

interface Summary {
  openTicketCount: number;
  claimedTicketCount: number;
  memberCount: number;
  recentTickets: TicketListItem[];
}

export function DashboardHomePage() {
  const { user } = useAuth();
  const orgId = user?.org_id;
  const [summary, setSummary] = useState<Summary | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isManager, setIsManager] = useState(false);

  // The setup list is for whoever can do the setup: owners and admins.
  useEffect(() => {
    if (!orgId || !user?.id) return;
    let cancelled = false;
    api.roles
      .listForMember(orgId, user.id)
      .then((roles) => {
        if (!cancelled) setIsManager(roles.some((r) => r.name === "org_owner" || r.name === "org_admin"));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [orgId, user?.id]);

  useEffect(() => {
    if (!orgId) return;
    let cancelled = false;
    setIsLoading(true);
    setError(null);

    // No dashboard-summary endpoint exists on the backend — this composes
    // the existing ticket search and member search endpoints instead of
    // inventing a new one, per Phase 2B scope (use existing APIs only).
    Promise.all([
      api.tickets.search(orgId, { status: "open", page_size: 1 }),
      api.tickets.search(orgId, { status: "claimed", page_size: 1 }),
      api.organizations.searchMembers(orgId, { page_size: 1 }),
      api.tickets.search(orgId, { sort: "-created_at", page_size: 5 }),
    ])
      .then(([openTickets, claimedTickets, members, recent]) => {
        if (cancelled) return;
        setSummary({
          openTicketCount: openTickets.total,
          claimedTicketCount: claimedTickets.total,
          memberCount: members.total,
          recentTickets: recent.data,
        });
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof ApiRequestError ? err.message : "Failed to load dashboard data.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [orgId]);

  return (
    <div>
      <h1>
        {tr("Welcome")}
        {user ? `, ${user.display_name}` : ""}
      </h1>
      {orgId && isManager && <GettingStarted orgId={orgId} />}

      {error && <ErrorState message={error} />}

      {isLoading ? (
        <LoadingState label="Loading dashboard…" />
      ) : (
        summary && (
          <>
            <div className={styles.statGrid}>
              <Link to="/tickets" className={styles.statCard}>
                <span className={styles.statValue}>{summary.openTicketCount}</span>
                <span className={styles.statLabel}><T>Open tickets</T></span>
              </Link>
              <Link to="/tickets" className={styles.statCard}>
                <span className={styles.statValue}>{summary.claimedTicketCount}</span>
                <span className={styles.statLabel}><T>Claimed tickets</T></span>
              </Link>
              <Link to="/members" className={styles.statCard}>
                <span className={styles.statValue}>{summary.memberCount}</span>
                <span className={styles.statLabel}><T>Members</T></span>
              </Link>
            </div>

            <section className={styles.recentSection}>
              <h2><T>Recent tickets</T></h2>
              {summary.recentTickets.length === 0 ? (
                <p className={styles.emptyHint}><T>No tickets yet.</T></p>
              ) : (
                <ul className={styles.recentList}>
                  {summary.recentTickets.map((ticket) => (
                    <li key={ticket.id} className={styles.recentItem}>
                      <Link to={`/tickets/${ticket.id}`} className={styles.recentTitle}>
                        #{ticket.ticket_number} {ticket.title}
                      </Link>
                      <StatusBadge status={ticket.status} />
                    </li>
                  ))}
                </ul>
              )}
              <Link to="/tickets" className={styles.viewAllLink}>
                <T>View all tickets →</T>
              </Link>
            </section>
          </>
        )
      )}
    </div>
  );
}
