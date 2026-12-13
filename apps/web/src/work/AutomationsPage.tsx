import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import {
  PRIORITIES,
  type Automation,
  type AutomationAction,
  type AutomationState,
  type AutomationTransition,
  type ChecklistItem,
  type TransitionRule,
  type Project,
  type ProjectMember,
} from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad, useOrgMembers } from "./workUtils";
import { T, tr } from "../i18n/I18n";

interface AutomationDetail {
  automation: Automation;
  states: AutomationState[];
  transitions: (AutomationTransition & { actions: AutomationAction[]; checklist: ChecklistItem[]; rules: TransitionRule[] })[];
}

const ACTION_LABELS: Record<string, string> = {
  change_priority: "Change priority",
  assign_user: "Assign to",
  send_notification: "Notify",
  create_activity_log: "Log activity",
};

async function load(projectId: string): Promise<{ project: Project; members: ProjectMember[]; automations: AutomationDetail[] }> {
  const [project, members, automations] = await Promise.all([
    api.work.getProject(projectId),
    api.work.listProjectMembers(projectId),
    api.work.listAutomations(projectId),
  ]);
  const details = await Promise.all(
    automations
      .filter((a) => a.status === "active")
      .map(async (automation) => {
        const [states, transitions] = await Promise.all([
          api.work.listStates(automation.id),
          api.work.listTransitions(automation.id),
        ]);
        return {
          automation,
          states: [...states].sort((a, b) => a.position - b.position),
          transitions: await Promise.all(
            transitions.map(async (t) => {
              const [actions, checklist, rules] = await Promise.all([
                api.work.listActions(t.id),
                api.work.listChecklistItems(t.id),
                api.work.listRules(t.id),
              ]);
              return { ...t, actions, checklist, rules };
            }),
          ),
        };
      }),
  );
  return { project, members, automations: details };
}

function describeAction(action: AutomationAction, names: (id: string) => string): string {
  const c = action.config;
  switch (action.action_type) {
    case "change_priority":
      return `Change priority to ${String(c.priority)}`;
    case "assign_user":
      return `Assign to ${names(String(c.assignee_user_id))}`;
    case "send_notification":
      return `Notify ${names(String(c.recipient_user_id))}: “${String(c.body ?? "")}”`;
    case "create_activity_log":
      return `Log: “${String(c.message ?? "")}”`;
    default:
      return action.action_type;
  }
}

export function AutomationsPage() {
  const { projectId = "" } = useParams();
  const { user } = useAuth();
  const orgMembers = useOrgMembers(user?.org_id);
  const { value, error, isLoading, reload } = useLoad(() => load(projectId), [projectId], "Failed to load automations.");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [steps, setSteps] = useState("Open, Escalated");

  async function run(action: () => Promise<unknown>, fallback: string) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reload();
    } catch (err) {
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  if (isLoading && !value) return <LoadingState label="Loading automations…" />;
  if (error) return <ErrorState message={error} onRetry={reload} />;
  if (!value) return null;
  const { project, members, automations } = value;
  const activeMembers = members.filter((m) => m.status === "active");
  const names = (id: string) => memberName(orgMembers, id);

  function createAutomation(event: FormEvent) {
    event.preventDefault();
    const stepNames = steps
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!name.trim() || stepNames.length < 2) {
      setActionError("Give the automation a name and at least two steps, separated by commas.");
      return;
    }
    void run(async () => {
      const automation = await api.work.createAutomation(project.id, name.trim());
      const created: AutomationState[] = [];
      for (const [index, stepName] of stepNames.entries()) {
        created.push(
          await api.work.createState(automation.id, stepName, {
            is_initial: index === 0,
            is_final: index === stepNames.length - 1,
          }),
        );
      }
      for (let i = 0; i < created.length - 1; i++) {
        await api.work.createTransition(automation.id, `Move to ${created[i + 1].name}`, created[i].id, created[i + 1].id);
      }
      setName("");
    }, "Could not create the automation.");
  }

  return (
    <div>
      <p>
        <Link to={`/projects/${project.id}`}>← Back to {project.name}</Link>
      </p>
      <div className={styles.header}>
        <h1><T>Automations</T></h1>
        <span className={styles.muted}>
          <T>Steps a task goes through. Each move between steps can change the task or notify someone automatically.</T>
        </span>
      </div>
      {actionError && <ErrorState message={actionError} />}

      <form className={styles.form} onSubmit={createAutomation} aria-label="Create automation">
        <label>
          <T>Automation name</T>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
        </label>
        <label>
          Steps (comma-separated)
          <input value={steps} onChange={(e) => setSteps(e.target.value)} />
        </label>
        <button type="submit" aria-busy={busy || undefined} disabled={busy}>
          <T>Create automation</T>
        </button>
      </form>

      {automations.length === 0 && <EmptyState message="No automations yet." />}
      {automations.map(({ automation, states, transitions }) => (
        <section key={automation.id} className={styles.section} aria-label={`Automation ${automation.name}`}>
          <h2>{automation.name}</h2>
          <p className={styles.muted}>Steps: {states.map((s) => s.name).join(" → ")}</p>
          {transitions.map((t) => (
            <div key={t.id} className={styles.notice} aria-label={`Step change ${t.name}`}>
              <strong>{t.name}</strong>
              {t.actions.length === 0 ? (
                <p className={styles.muted}><T>Does nothing else yet.</T></p>
              ) : (
                <ul className={styles.list}>
                  {t.actions.map((a) => (
                    <li key={a.id}>{describeAction(a, names)}</li>
                  ))}
                </ul>
              )}
              <GateSettings
                transitionName={t.name}
                checklist={t.checklist}
                approvalRule={t.rules.find((r) => r.rule_type === "required_approval") ?? null}
                busy={busy}
                onAddItem={(label) => void run(() => api.work.addChecklistItem(t.id, label), "Could not add the item.")}
                onDeleteItem={(id) => void run(() => api.work.deleteChecklistItem(id), "Could not remove the item.")}
                onApproval={(on, ruleId) =>
                  void run(
                    () => (on ? api.work.addRule(t.id, "required_approval") : api.work.deleteRule(ruleId ?? "")),
                    "Could not change the approval setting.",
                  )
                }
              />
              <AddActionForm
                transitionName={t.name}
                members={activeMembers}
                names={names}
                busy={busy}
                onAdd={(type, config) => void run(() => api.work.addAction(t.id, type, config), "Could not add the action.")}
              />
            </div>
          ))}
        </section>
      ))}
    </div>
  );
}

function AddActionForm(props: {
  transitionName: string;
  members: ProjectMember[];
  names: (id: string) => string;
  busy: boolean;
  onAdd: (type: string, config: Record<string, unknown>) => void;
}) {
  const [type, setType] = useState("change_priority");
  const [priority, setPriority] = useState("critical");
  const [userId, setUserId] = useState("");
  const [message, setMessage] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    if (type === "change_priority") props.onAdd(type, { priority });
    else if (type === "assign_user" && userId) props.onAdd(type, { assignee_user_id: userId });
    else if (type === "send_notification" && userId)
      props.onAdd(type, { recipient_user_id: userId, channel: "in_app", subject: props.transitionName, body: message || props.transitionName });
    else if (type === "create_activity_log") props.onAdd(type, { message: message || props.transitionName });
  }

  const needsUser = type === "assign_user" || type === "send_notification";
  const needsMessage = type === "send_notification" || type === "create_activity_log";
  return (
    <form className={styles.form} onSubmit={submit} aria-label={`Add action to ${props.transitionName}`}>
      <label>
        <T>Then</T>
        <select aria-label="Action" value={type} onChange={(e) => setType(e.target.value)}>
          {Object.entries(ACTION_LABELS).map(([value, label]) => (
            <option key={value} value={value}>
              {tr(label)}
            </option>
          ))}
        </select>
      </label>
      {type === "change_priority" && (
        <label>
          <T>Priority</T>
          <select aria-label="Action priority" value={priority} onChange={(e) => setPriority(e.target.value)}>
            {PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {tr(p)}
              </option>
            ))}
          </select>
        </label>
      )}
      {needsUser && (
        <label>
          <T>Member</T>
          <select aria-label="Action member" value={userId} onChange={(e) => setUserId(e.target.value)}>
            <option value="">{tr("Choose…")}</option>
            {props.members.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {props.names(m.user_id)}
              </option>
            ))}
          </select>
        </label>
      )}
      {needsMessage && (
        <label>
          <T>Message</T>
          <input aria-label="Action message" value={message} onChange={(e) => setMessage(e.target.value)} maxLength={500} />
        </label>
      )}
      <button type="submit" aria-busy={props.busy || undefined} disabled={props.busy || (needsUser && !userId)}>
        <T>Add action</T>
      </button>
    </form>
  );
}


function GateSettings(props: {
  transitionName: string;
  checklist: ChecklistItem[];
  approvalRule: TransitionRule | null;
  busy: boolean;
  onAddItem: (label: string) => void;
  onDeleteItem: (id: string) => void;
  onApproval: (on: boolean, ruleId?: string) => void;
}) {
  const [label, setLabel] = useState("");
  return (
    <div aria-label={`Gates of ${props.transitionName}`}>
      <label className={styles.muted}>
        <input
          type="checkbox"
          aria-label={`Requires approval for ${props.transitionName}`}
          checked={!!props.approvalRule}
          disabled={props.busy}
          onChange={(e) => props.onApproval(e.target.checked, props.approvalRule?.id)}
        />{" "}
        {tr("Needs a teammate's approval")}
      </label>
      {props.checklist.length > 0 && (
        <ul className={styles.list} aria-label={`Checklist of ${props.transitionName}`}>
          {props.checklist.map((item) => (
            <li key={item.id}>
              <span>☐ {item.label}</span>
              <button type="button" className={`danger ${styles.secondary}`} disabled={props.busy} onClick={() => props.onDeleteItem(item.id)}>
                {tr("Remove")}
              </button>
            </li>
          ))}
        </ul>
      )}
      <form
        className={styles.form}
        aria-label={`Add checklist item to ${props.transitionName}`}
        onSubmit={(e) => {
          e.preventDefault();
          if (label.trim()) {
            props.onAddItem(label.trim());
            setLabel("");
          }
        }}
      >
        <label>
          {tr("Checklist item")}
          <input aria-label="Checklist item" value={label} onChange={(e) => setLabel(e.target.value)} maxLength={200} />
        </label>
        <button type="submit" aria-busy={props.busy || undefined} disabled={props.busy || !label.trim()}>
          {tr("Add item")}
        </button>
      </form>
    </div>
  );
}
