import { useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { Pagination } from "../components/Pagination";
import styles from "../pages/Work.module.css";
import { useLoad } from "../work/workUtils";
import { T, dateLocale, tr } from "../i18n/I18n";
import { customerName, paidText } from "./customerText";

/** Everyone who opened a ticket or bought, newest activity first. */
export function CustomersPage() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const { value, error, isLoading, reload } = useLoad(
    () => api.work.listCustomers(orgId, { page, q: query }),
    [orgId, page, query],
    "Failed to load customers.",
  );

  return (
    <div>
      <div className={styles.header}>
        <h1><T>Customers</T></h1>
        <span className={styles.muted}><T>Everyone who opened a ticket or bought, with what they paid.</T></span>
      </div>
      <form
        className={styles.form}
        role="search"
        onSubmit={(event) => { event.preventDefault(); setQuery(search); setPage(1); }}
      >
        <label>
          <T>Search by name or Discord ID</T>
          <input value={search} maxLength={100} onChange={(e) => setSearch(e.target.value)} />
        </label>
        <button type="submit"><T>Search</T></button>
      </form>
      {isLoading && !value && <LoadingState label="Loading customers…" />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {value && value.data.length === 0 && (
        <EmptyState message={query ? "No customer matches this search." : "No customers yet. They appear when someone opens a ticket."} />
      )}
      {value && value.data.length > 0 && (
        <>
          <table className={styles.table} aria-label={tr("Customers")}>
            <thead>
              <tr>
                <th><T>Customer</T></th>
                <th><T>Tickets</T></th>
                <th><T>Open now</T></th>
                <th><T>Orders</T></th>
                <th><T>Paid</T></th>
                <th><T>Last seen</T></th>
              </tr>
            </thead>
            <tbody>
              {value.data.map((c) => (
                <tr key={c.discord_user_id}>
                  <td><Link to={`/customers/${c.discord_user_id}`}>{customerName(c)}</Link></td>
                  <td>{c.tickets}</td>
                  <td>{c.open_tickets}</td>
                  <td>{c.orders}</td>
                  <td>{paidText(c.paid)}</td>
                  <td>{c.last_seen_at ? new Date(c.last_seen_at).toLocaleDateString(dateLocale()) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <Pagination page={page} totalPages={value.total_pages} total={value.total} onPageChange={setPage} />
        </>
      )}
    </div>
  );
}
