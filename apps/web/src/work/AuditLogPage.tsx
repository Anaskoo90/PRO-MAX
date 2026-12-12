import { useState } from "react";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { memberName, useLoad, useOrgMembers } from "./workUtils";

const SOURCES = ["", "identity", "projects", "tasks", "boards", "workflow_engine", "ticket_system", "discord_integration"];

export function AuditLogPage() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const members = useOrgMembers(orgId);
  const [source, setSource] = useState("");
  const { value, error, isLoading, reload } = useLoad(
    () => api.work.listAuditLog(orgId, { source: source || undefined, limit: 200 }),
    [orgId, source],
    "Failed to load the audit log.",
  );

  return (
    <div>
      <div className={styles.header}>
        <h1>Audit log</h1>
        <span className={styles.muted}>Who did what, newest first (last 200 entries).</span>
      </div>
      <div className={styles.form}>
        <label>
          Area
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            {SOURCES.map((s) => (
              <option key={s} value={s}>
                {s === "" ? "All" : s.replace("_", " ")}
              </option>
            ))}
          </select>
        </label>
      </div>
      {isLoading && !value && <LoadingState label="Loading audit log…" />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {value && value.length === 0 && <EmptyState message="No entries." />}
      {value && value.length > 0 && (
        <table className={styles.table} aria-label="Audit log entries">
          <thead>
            <tr>
              <th>When</th>
              <th>Who</th>
              <th>Area</th>
              <th>Action</th>
              <th>On</th>
            </tr>
          </thead>
          <tbody>
            {value.map((entry) => (
              <tr key={entry.id}>
                <td>{new Date(entry.occurred_at).toLocaleString()}</td>
                <td>{entry.actor_user_id ? memberName(members, entry.actor_user_id) : "System"}</td>
                <td>{entry.source}</td>
                <td>{entry.action.replaceAll("_", " ")}</td>
                <td>{entry.resource_type}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
