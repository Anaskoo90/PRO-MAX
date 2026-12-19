import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiRequestError, type CommissionRule, type CommissionStatement } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { T, dateLocale, tr } from "../i18n/I18n";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad, useOrgMembers } from "../work/workUtils";
import { formatMoney } from "./orderLabels";

function thisMonth(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function money(values: Record<string, string>): string {
  const entries = Object.entries(values);
  return entries.length ? entries.map(([currency, amount]) => formatMoney(amount, currency)).join(" + ") : "—";
}

function describeRule(rule: CommissionRule): string {
  return rule.kind === "percent" ? `${rule.value}% ${tr("of each order")}` : `${formatMoney(rule.value, rule.currency ?? "")} ${tr("per order")}`;
}

/** Staff commissions: rules, monthly statements, approval, CSV. Recorded only; never paid out here. */
export function CommissionsPage() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const members = useOrgMembers(orgId);
  const [month, setMonth] = useState(thisMonth);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [ruleFor, setRuleFor] = useState("");
  const [kind, setKind] = useState<"percent" | "fixed">("percent");
  const [value, setValue] = useState("");
  const [currency, setCurrency] = useState("USD");
  const { value: rules, reload: reloadRules } = useLoad(() => api.work.listCommissionRules(orgId), [orgId], "Failed to load the rules.");
  const { value: statements, error, isLoading, reload } = useLoad(
    () => api.work.commissionStatements(orgId, month),
    [orgId, month],
    "Failed to load the statements.",
  );
  // Owners and admins manage rules and approve; everyone else sees only their own statement.
  const { value: myRoles } = useLoad(() => api.roles.listForMember(orgId, user?.id ?? ""), [orgId, user?.id], "");
  const [refused, setRefused] = useState(false);
  const isManager = !refused && !!myRoles?.some((r) => r.name === "org_owner" || r.name === "org_admin");
  const validValue = /^\d{1,8}(\.\d{1,2})?$/.test(value.trim()) && (kind === "fixed" || Number(value) <= 100);

  async function run(action: () => Promise<unknown>, fallback: string) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reloadRules();
      reload();
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 403) setRefused(true);
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  async function downloadCsv() {
    try {
      const blob = await api.work.commissionStatementsCsv(orgId, month);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `commissions-${month}.csv`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setActionError(errorMessage(err, "Could not download the file."));
    }
  }

  return (
    <div>
      <div className={styles.header}>
        <h1>
          <T>Commissions</T>
        </h1>
        <span className={styles.muted}>
          <T>Calculated from paid orders. Recorded only: GuildDesk never pays anyone.</T>
        </span>
      </div>
      {actionError && <ErrorState message={actionError} />}

      <section className={styles.section} aria-label="Commission rules">
        <h2>
          <T>Rules</T>
        </h2>
        {rules && rules.length === 0 && (
          <p className={styles.muted}>
            <T>No commission rules yet.</T>
          </p>
        )}
        {rules && rules.length > 0 && (
          <ul className={styles.list}>
            {rules.map((r) => (
              <li key={r.user_id}>
                <span>{memberName(members, r.user_id)}</span>
                <span>
                  {describeRule(r)}{" "}
                  {isManager && (
                    <button
                      type="button"
                      className={`danger ${styles.secondary}`}
                      disabled={busy}
                      onClick={() => void run(() => api.work.deleteCommissionRule(orgId, r.user_id), "Could not remove the rule.")}
                    >
                      <T>Remove</T>
                    </button>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
        {isManager && (
          <form
            className={styles.form}
            aria-label="Set commission rule"
            onSubmit={(e) => {
              e.preventDefault();
              if (!ruleFor || !validValue) return;
              void run(async () => {
                await api.work.setCommissionRule(orgId, ruleFor, { kind, value: value.trim(), currency: kind === "fixed" ? currency : null });
                setValue("");
              }, "Could not save the rule.");
            }}
          >
            <label>
              <T>Member</T>
              <select aria-label="Rule member" value={ruleFor} onChange={(e) => setRuleFor(e.target.value)}>
                <option value="">{tr("Choose a member…")}</option>
                {members.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.display_name || m.email}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <T>Type</T>
              <select aria-label="Rule type" value={kind} onChange={(e) => setKind(e.target.value as "percent" | "fixed")}>
                <option value="percent">{tr("Percent of the order")}</option>
                <option value="fixed">{tr("Fixed amount per order")}</option>
              </select>
            </label>
            <label>
              <T>Value</T>
              <input aria-label="Rule value" value={value} onChange={(e) => setValue(e.target.value)} inputMode="decimal" size={8} />
            </label>
            {kind === "fixed" && (
              <label>
                <T>Currency</T>
                <select aria-label="Rule currency" value={currency} onChange={(e) => setCurrency(e.target.value)}>
                  {["USD", "EGP", "SAR", "AED", "EUR"].map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button type="submit" aria-busy={busy || undefined} disabled={busy || !ruleFor || !validValue}>
              <T>Save rule</T>
            </button>
          </form>
        )}
      </section>

      <div className={styles.form}>
        <label>
          <T>Month</T>
          <input aria-label="Month" type="month" value={month} onChange={(e) => e.target.value && setMonth(e.target.value)} />
        </label>
        <button type="button" className={styles.secondary} onClick={() => void downloadCsv()}>
          <T>Download CSV</T>
        </button>
      </div>

      {isLoading && !statements && <LoadingState label="Loading statements…" />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {statements && statements.length === 0 && <EmptyState message="No commissions this month." />}
      {statements?.map((s: CommissionStatement) => (
        <section key={s.user_id} className={styles.section} aria-label={`Statement of ${memberName(members, s.user_id)}`}>
          <div className={styles.header}>
            <h2>{memberName(members, s.user_id)}</h2>
            <strong>
              <T>Commission</T>: {money(s.totals)}
            </strong>
          </div>
          <p className={styles.muted}>
            <T>Paid sales</T>: {money(s.sales)}
            {Object.keys(s.refunded).length > 0 && ` · ${tr("Taken out by refunds")}: ${money(s.refunded)}`}
          </p>
          <table className={styles.table} aria-label={`Orders of ${memberName(members, s.user_id)}`}>
            <thead>
              <tr>
                <th>#</th>
                <th><T>Product or service</T></th>
                <th><T>Date</T></th>
                <th><T>Amount</T></th>
                <th><T>Commission</T></th>
              </tr>
            </thead>
            <tbody>
              {/* One line per payment or refund this month; a refund takes its commission back. */}
              {s.lines.map((l, index) => (
                <tr key={`${l.order_id}-${index}`}>
                  <td>{l.order_number}</td>
                  <td>
                    <Link to={`/orders/${l.order_id}`}>{l.title}</Link>
                    {l.refunded && ` (${tr("Refund")})`}
                  </td>
                  <td>{new Date(l.paid_at).toLocaleDateString(dateLocale())}</td>
                  <td>{l.refunded ? formatMoney(`-${l.amount}`, l.currency) : formatMoney(l.amount, l.currency)}</td>
                  <td>{formatMoney(l.commission_amount, l.commission_currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p>
            {s.approved_at ? (
              <span className={styles.badge}>
                {tr("Approved")} {new Date(s.approved_at).toLocaleDateString(dateLocale())}: {money(s.approved_totals ?? {})}
              </span>
            ) : (
              <span className={styles.muted}>
                <T>Not approved yet</T>
              </span>
            )}{" "}
            {s.changed_since_approval && (
              <strong role="status">
                <T>Changed since approval</T>
              </strong>
            )}{" "}
            {isManager && (!s.approved_at || s.changed_since_approval) && (
              <button
                type="button"
                disabled={busy}
                className={styles.button}
                onClick={() => void run(() => api.work.approveCommissionStatement(orgId, s.user_id, month), "Could not approve.")}
              >
                <T>Approve this statement</T>
              </button>
            )}
          </p>
        </section>
      ))}
    </div>
  );
}
