import type { AutomationTransition } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { tr } from "../i18n/I18n";
import styles from "../pages/Work.module.css";
import { memberName, useLoad, useOrgMembers } from "./workUtils";

/** One step change a task can take now: its checklist and approval (if any), then the run button. */
export function TransitionGate(props: {
  automationId: string;
  transition: AutomationTransition;
  taskId: string;
  currentUserId: string | undefined;
  orgMembers: ReturnType<typeof useOrgMembers>;
  busy: boolean;
  run: (action: () => Promise<unknown>, fallback: string) => Promise<void>;
}) {
  const { automationId, transition: t, taskId, currentUserId, orgMembers, busy, run } = props;
  const { value, reload } = useLoad(
    async () => {
      const [checklist, rules, gate] = await Promise.all([
        api.work.listChecklistItems(t.id),
        api.work.listRules(t.id),
        api.work.transitionGate(t.id, taskId),
      ]);
      return { checklist, needsApproval: rules.some((r) => r.rule_type === "required_approval"), gate };
    },
    [t.id, taskId],
    "",
  );
  const act = (action: () => Promise<unknown>, fallback: string) => run(action, fallback).then(reload);
  if (!value) return null;
  const { checklist, needsApproval, gate } = value;
  const done = new Set(gate.completed_checklist_item_ids);
  const approval = gate.approval;
  const approved = approval?.status === "approved";
  const ready = checklist.every((i) => done.has(i.id)) && (!needsApproval || approved);

  return (
    <div className={styles.card} aria-label={`Step change ${t.name}`}>
      {checklist.length > 0 && (
        <ul className={styles.list} aria-label={`Checklist for ${t.name}`}>
          {checklist.map((item) => (
            <li key={item.id}>
              <span>
                {done.has(item.id) ? "☑" : "☐"} {item.label}
              </span>
              {!done.has(item.id) && (
                <button
                  type="button"
                  className={styles.secondary}
                  disabled={busy}
                  onClick={() => void act(() => api.work.completeChecklistItem(item.id, taskId), "Could not tick the item.")}
                >
                  {tr("Mark done")}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {needsApproval && (
        <p aria-label={`Approval for ${t.name}`}>
          {!approval || approval.status === "rejected" ? (
            <>
              {approval?.status === "rejected" && <span className={styles.badge}>{tr("Rejected")}</span>}{" "}
              <button
                type="button"
                className={styles.secondary}
                disabled={busy}
                onClick={() => void act(() => api.work.requestApproval(t.id, taskId), "Could not ask for approval.")}
              >
                {tr("Ask for approval")}
              </button>
            </>
          ) : approval.status === "pending" ? (
            <>
              <span className={styles.badge}>
                {tr("Waiting for approval")} · {memberName(orgMembers, approval.requested_by)}
              </span>{" "}
              {approval.requested_by !== currentUserId && (
                <>
                  <button
                    type="button"
                    className={styles.button}
                    disabled={busy}
                    onClick={() => void act(() => api.work.decideApproval(approval.id, true), "Could not approve.")}
                  >
                    {tr("Approve")}
                  </button>{" "}
                  <button
                    type="button"
                    className={`danger ${styles.secondary}`}
                    disabled={busy}
                    onClick={() => void act(() => api.work.decideApproval(approval.id, false), "Could not reject.")}
                  >
                    {tr("Reject")}
                  </button>
                </>
              )}
            </>
          ) : (
            <span className={styles.badge}>{tr("Approved")}</span>
          )}
        </p>
      )}
      <button
        type="button"
        disabled={busy || !ready}
        title={ready ? undefined : tr("Finish the checklist and get the approval first")}
        onClick={() => void run(() => api.work.runTransition(automationId, taskId, t.id), `Could not run “${t.name}”.`)}
      >
        {t.name}
      </button>
    </div>
  );
}
