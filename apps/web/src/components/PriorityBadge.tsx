import type { TicketPriority } from "@guilddesk/api-client";
import styles from "./PriorityBadge.module.css";
import { tr } from "../i18n/I18n";
import { PRIORITY_LABELS } from "./priorityLabels";


export function PriorityBadge({ priority }: { priority: TicketPriority | undefined }) {
  const value = priority ?? "normal";
  return <span className={`${styles.badge} ${styles[value] ?? ""}`}>{tr(PRIORITY_LABELS[value])}</span>;
}
