import styles from "./StatusBadge.module.css";
import { tr } from "../i18n/I18n";

const LABELS: Record<string, string> = {
  open: "Open",
  claimed: "Claimed",
  resolved: "Resolved",
  closed: "Closed",
  active: "Active",
  pending_verification: "Pending verification",
  suspended: "Suspended",
  deactivated: "Deactivated",
};

export function StatusBadge({ status }: { status: string }) {
  const className = [styles.badge, styles[status]].filter(Boolean).join(" ");
  return <span className={className}>{tr(LABELS[status] ?? status)}</span>;
}
