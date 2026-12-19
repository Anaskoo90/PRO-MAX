import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { T, tr } from "../i18n/I18n";
import styles from "../pages/Work.module.css";
import own from "./ReportsPage.module.css";
import { memberName, useLoad, useOrgMembers } from "../work/workUtils";
import { formatMoney } from "../orders/orderLabels";

function thisMonth(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function money(values: Record<string, string>): string {
  const entries = Object.entries(values);
  return entries.length ? entries.map(([currency, amount]) => formatMoney(amount, currency)).join(" + ") : "—";
}

/**
 * Monthly report for owners and admins: what the support team did, what was sold, what each person
 * is owed. Built from tickets, the payments ledger and commission statements already recorded.
 */
export function ReportsPage() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const members = useOrgMembers(orgId);
  const [month, setMonth] = useState(thisMonth);
  const [names, setNames] = useState<Record<string, string>>({});
  const { value: report, error, isLoading, reload } = useLoad(
    () => api.work.monthlyReport(orgId, month),
    [orgId, month],
    "Failed to load the report.",
  );

  useEffect(() => {
    const ids = (report?.staff ?? []).map((s) => s.discord_user_id).filter((id): id is string => Boolean(id));
    if (!orgId || ids.length === 0) return;
    let cancelled = false;
    api.ticketDetail
      .discordNames(orgId, ids)
      .then((found) => {
        if (!cancelled) setNames(found);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [orgId, report]);

  const who = (discordId: string | null, userId: string | null) => {
    if (userId) return memberName(members, userId);
    if (discordId) return names[discordId] ?? `${tr("Discord user")} ${discordId}`;
    return "—";
  };
  const forbidden = error && /permission|403|forbidden/i.test(error);

  return (
    <div>
      <div className={styles.header}>
        <h1><T>Reports</T></h1>
        <label>
          <T>Month</T>{" "}
          <input type="month" aria-label={tr("Month")} value={month} onChange={(e) => e.target.value && setMonth(e.target.value)} />
        </label>
      </div>
      <p className={styles.muted}>
        <T>How the support team did, what was sold and what each person is owed this month.</T>
      </p>

      {isLoading ? (
        <LoadingState label="Loading the report…" />
      ) : forbidden ? (
        <EmptyState message={tr("Only owners and admins can see reports.")} />
      ) : error ? (
        <ErrorState message={error} onRetry={reload} />
      ) : (
        report && (
          <>
            <div className={own.stats}>
              <div className={own.stat}><span className={own.value}>{report.tickets.opened}</span><span><T>Tickets opened</T></span></div>
              <div className={own.stat}><span className={own.value}>{report.tickets.closed}</span><span><T>Tickets closed</T></span></div>
              <div className={own.stat}><span className={own.value}>{report.tickets.open_now}</span><span><T>Open right now</T></span></div>
            </div>

            <section className={own.section} aria-labelledby="report-team">
              <h2 id="report-team"><T>Support team</T></h2>
              {report.staff.length === 0 ? (
                <p className={styles.muted}><T>No ticket activity this month.</T></p>
              ) : (
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th><T>Member</T></th>
                      <th><T>Closed</T></th>
                      <th><T>Resolved</T></th>
                      <th><T>Handling now</T></th>
                      <th><T>Average time to close</T></th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.staff.map((s) => (
                      <tr key={`${s.discord_user_id ?? ""}:${s.user_id ?? ""}`}>
                        <td>{who(s.discord_user_id, s.user_id)}</td>
                        <td>{s.closed}</td>
                        <td>{s.resolved}</td>
                        <td>{s.open_now}</td>
                        <td>{s.avg_hours_to_close === null ? "—" : `${s.avg_hours_to_close} ${tr("hours")}`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            <section className={own.section} aria-labelledby="report-revenue">
              <h2 id="report-revenue"><T>Revenue</T></h2>
              <p className={styles.muted}><T>Payments and refunds recorded this month. GuildDesk records payments; it never moves money.</T></p>
              {report.revenue.length === 0 ? (
                <p className={styles.muted}><T>No payments this month.</T></p>
              ) : (
                <table className={styles.table} aria-label={tr("Revenue")}>
                  <thead>
                    <tr>
                      <th><T>Currency</T></th>
                      <th><T>Received</T></th>
                      <th><T>Refunded</T></th>
                      <th><T>Net</T></th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.revenue.map((r) => (
                      <tr key={r.currency}>
                        <td>{r.currency}</td>
                        <td>{formatMoney(r.received, r.currency)} ({r.payments})</td>
                        <td>{r.refunds ? `${formatMoney(r.refunded, r.currency)} (${r.refunds})` : "—"}</td>
                        <td><strong>{formatMoney(r.net, r.currency)}</strong></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            <section className={own.section} aria-labelledby="report-commissions">
              <h2 id="report-commissions"><T>Commissions owed</T></h2>
              {report.commissions.length === 0 ? (
                <p className={styles.muted}><T>No commissions this month.</T></p>
              ) : (
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th><T>Member</T></th>
                      <th><T>Commission</T></th>
                      <th><T>Status</T></th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.commissions.map((c) => (
                      <tr key={c.user_id}>
                        <td>{memberName(members, c.user_id)}</td>
                        <td>{money(c.totals)}</td>
                        <td>{c.approved ? tr("Approved") : tr("Not approved yet")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <Link to="/commissions"><T>Review and approve statements →</T></Link>
            </section>
          </>
        )
      )}
    </div>
  );
}
