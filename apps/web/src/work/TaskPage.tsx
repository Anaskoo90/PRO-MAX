import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ApiRequestError,
  PRIORITIES,
  STATUS_LABELS,
  type Automation,
  type AutomationRun,
  type AutomationState,
  type AutomationTaskState,
  type AutomationTransition,
  type ProjectMember,
  type Task,
  type TaskAssignment,
} from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad, useOrgMembers } from "./workUtils";
import { TaskComments } from "./TaskComments";
import { TaskExtras } from "./TaskExtras";
import { TaskLinks } from "./TaskLinks";
import { TransitionGate } from "./TransitionGate";
import { T, dateLocale, tr } from "../i18n/I18n";

const ALL_STATUSES = Object.keys(STATUS_LABELS);

interface AutomationView {
  automation: Automation;
  states: AutomationState[];
  transitions: AutomationTransition[];
  taskState: AutomationTaskState | null;
  runs: AutomationRun[];
}

interface TaskView {
  task: Task;
  statuses: string[];
  assignments: TaskAssignment[];
  members: ProjectMember[];
  automations: AutomationView[];
}

async function loadAutomation(automation: Automation, taskId: string): Promise<AutomationView> {
  const [states, transitions] = await Promise.all([
    api.work.listStates(automation.id),
    api.work.listTransitions(automation.id),
  ]);
  let taskState: AutomationTaskState | null = null;
  let runs: AutomationRun[] = [];
  try {
    taskState = await api.work.getTaskState(automation.id, taskId);
    runs = await api.work.listRuns(automation.id, taskId);
  } catch (err) {
    // Not started for this task yet: the API answers 422 "not enrolled" (or 404).
    const notEnrolled =
      err instanceof ApiRequestError && (err.status === 404 || (err.status === 422 && /not enrolled/i.test(err.message)));
    if (!notEnrolled) throw err;
  }
  return { automation, states, transitions, taskState, runs };
}

async function loadTask(taskId: string): Promise<TaskView> {
  const task = await api.work.getTask(taskId);
  const [workflow, assignments, members, automations] = await Promise.all([
    api.work.getProjectWorkflow(task.project_id).catch(() => null),
    api.work.listAssignments(taskId),
    api.work.listProjectMembers(task.project_id),
    api.work.listAutomations(task.project_id).catch(() => [] as Automation[]),
  ]);
  return {
    task,
    statuses: workflow?.statuses ?? ALL_STATUSES,
    assignments,
    members,
    automations: await Promise.all(
      automations.filter((a) => a.status === "active").map((a) => loadAutomation(a, taskId)),
    ),
  };
}

export function TaskPage() {
  const { taskId = "" } = useParams();
  const { user } = useAuth();
  const orgMembers = useOrgMembers(user?.org_id);
  const { value, error, isLoading, reload } = useLoad(() => loadTask(taskId), [taskId], "Failed to load the task.");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [editing, setEditing] = useState<{ title: string; description: string } | null>(null);
  const [assigneeId, setAssigneeId] = useState("");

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

  if (isLoading && !value) return <LoadingState label="Loading task…" />;
  if (error) {
    return /not found|not accessible|permission/i.test(error) ? (
      <div>
        <h1><T>Task not found</T></h1>
        <p>
          <Link to="/work"><T>Back to Work</T></Link>
        </p>
      </div>
    ) : (
      <ErrorState message={error} onRetry={reload} />
    );
  }
  if (!value) return null;

  const { task, statuses, assignments, members, automations } = value;
  const statusOptions = statuses.includes(task.status) ? statuses : [task.status, ...statuses];
  const assignable = members.filter((m) => m.status === "active" && !assignments.some((a) => a.user_id === m.user_id));

  function saveDetails(event: FormEvent) {
    event.preventDefault();
    if (!editing) return;
    void run(async () => {
      await api.work.updateTask(task.id, { title: editing.title.trim(), description: editing.description });
      setEditing(null);
    }, "Could not save the task.");
  }

  return (
    <div>
      <p>
        <Link to={`/projects/${task.project_id}`}><T>← Back to project</T></Link>
      </p>
      <div className={styles.header}>
        <h1>{task.title}</h1>
        {task.is_overdue && <span className={`${styles.badge} ${styles.priority_critical}`}><T>Overdue</T></span>}
      </div>
      {actionError && <ErrorState message={actionError} />}

      <div className={styles.grid2}>
        <section className={styles.section} aria-label="Details">
          <h2><T>Details</T></h2>
          {editing ? (
            <form className={styles.form} onSubmit={saveDetails} aria-label="Edit task">
              <label>
                <T>Title</T>
                <input
                  value={editing.title}
                  onChange={(e) => setEditing({ ...editing, title: e.target.value })}
                  maxLength={300}
                />
              </label>
              <label>
                <T>Description</T>
                <textarea
                  value={editing.description}
                  onChange={(e) => setEditing({ ...editing, description: e.target.value })}
                />
              </label>
              <button type="submit" aria-busy={busy || undefined} disabled={busy || !editing.title.trim()}>
                <T>Save</T>
              </button>
              <button type="button" className={styles.secondary} onClick={() => setEditing(null)}>
                <T>Cancel</T>
              </button>
            </form>
          ) : (
            <>
              <p>{task.description || <span className={styles.muted}><T>No description.</T></span>}</p>
              <button
                type="button"
                className={styles.secondary}
                onClick={() => setEditing({ title: task.title, description: task.description })}
              >
                <T>Edit</T>
              </button>
            </>
          )}
          <div className={styles.form}>
            <label>
              <T>Status</T>
              <select
                aria-label="Status"
                value={task.status}
                disabled={busy}
                onChange={(e) => void run(() => api.work.changeTaskStatus(task.id, e.target.value), "Could not change the status.")}
              >
                {statusOptions.map((s) => (
                  <option key={s} value={s}>
                    {tr(STATUS_LABELS[s] ?? s)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <T>Priority</T>
              <select
                aria-label="Priority"
                value={task.priority}
                disabled={busy}
                onChange={(e) =>
                  void run(() => api.work.changeTaskPriority(task.id, e.target.value), "Could not change the priority.")
                }
              >
                {PRIORITIES.map((p) => (
                  <option key={p} value={p}>
                    {tr(p)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <T>Due date</T>
              <input
                type="date"
                value={task.due_date ? task.due_date.slice(0, 10) : ""}
                disabled={busy}
                onChange={(e) =>
                  void run(
                    () =>
                      api.work.setTaskDueDate(task.id, e.target.value ? new Date(`${e.target.value}T12:00:00Z`).toISOString() : null),
                    "Could not set the due date.",
                  )
                }
              />
            </label>
          </div>
        </section>

        <section className={styles.section} aria-label="Assignees">
          <h2><T>Assignees</T></h2>
          {assignments.length === 0 ? (
            <p className={styles.muted}><T>Nobody is assigned.</T></p>
          ) : (
            <ul className={styles.list}>
              {assignments.map((a) => (
                <li key={a.id}>
                  <span>{memberName(orgMembers, a.user_id)}</span>
                  <button
                    type="button"
                    className={`danger ${styles.secondary}`}
                    disabled={busy}
                    onClick={() => void run(() => api.work.unassignTask(task.id, a.user_id), "Could not remove the assignee.")}
                  >
                    <T>Remove</T>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {assignable.length > 0 && (
            <form
              className={styles.form}
              aria-label="Assign task"
              onSubmit={(event) => {
                event.preventDefault();
                if (!assigneeId) return;
                void run(async () => {
                  await api.work.assignTask(task.id, assigneeId);
                  setAssigneeId("");
                }, "Could not assign the task.");
              }}
            >
              <label>
                <T>Assign to</T>
                <select value={assigneeId} onChange={(e) => setAssigneeId(e.target.value)}>
                  <option value="">{tr("Choose a project member…")}</option>
                  {assignable.map((m) => (
                    <option key={m.user_id} value={m.user_id}>
                      {memberName(orgMembers, m.user_id)}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" aria-busy={busy || undefined} disabled={busy || !assigneeId}>
                <T>Assign</T>
              </button>
            </form>
          )}
        </section>
      </div>

      <TaskExtras
        task={task}
        canManage={members.some((m) => m.user_id === user?.id && m.status === "active" && ["owner", "admin", "contributor"].includes(m.role))}
        onChanged={reload}
      />

      <TaskLinks
        taskId={task.id}
        orgId={user?.org_id ?? ""}
        canManage={members.some((m) => m.user_id === user?.id && m.status === "active" && ["owner", "admin", "contributor"].includes(m.role))}
      />

      <TaskComments
        taskId={task.id}
        currentUserId={user?.id}
        members={members}
        orgMembers={orgMembers}
        canModerate={members.some((m) => m.user_id === user?.id && m.status === "active" && ["owner", "admin", "contributor"].includes(m.role))}
      />

      <section className={styles.section} aria-label="Automations for this task">
        <h2><T>Automations</T></h2>
        {automations.length === 0 ? (
          <p className={styles.muted}>
            <T>No automations in this project.</T> <Link to={`/projects/${task.project_id}/automations`}><T>Create one</T></Link>.
          </p>
        ) : (
          automations.map((view) => (
            <AutomationPanel key={view.automation.id} view={view} busy={busy} orgMembers={orgMembers} run={run} taskId={task.id} currentUserId={user?.id} />
          ))
        )}
      </section>
    </div>
  );
}

function AutomationPanel(props: {
  view: AutomationView;
  taskId: string;
  busy: boolean;
  orgMembers: ReturnType<typeof useOrgMembers>;
  currentUserId: string | undefined;
  run: (action: () => Promise<unknown>, fallback: string) => Promise<void>;
}) {
  const { view, taskId, busy, orgMembers, run } = props;
  const { automation, states, transitions, taskState, runs } = view;
  const stateName = (id: string) => states.find((s) => s.id === id)?.name ?? "Unknown";
  const available = taskState
    ? transitions.filter((t) => t.enabled && t.from_state_id === taskState.current_state_id)
    : [];

  return (
    <div className={styles.notice} aria-label={`Automation ${automation.name}`}>
      <strong>{automation.name}</strong>{" "}
      {taskState ? (
        <>
          <span className={styles.badge}>{tr("Current step:")} {stateName(taskState.current_state_id)}</span>
          <div className={styles.form}>
            {available.map((t) => (
              <TransitionGate
                key={t.id}
                automationId={automation.id}
                transition={t}
                taskId={taskId}
                currentUserId={props.currentUserId}
                orgMembers={orgMembers}
                busy={busy}
                run={run}
              />
            ))}
            {available.length === 0 && <span className={styles.muted}><T>No further steps.</T></span>}
          </div>
          {runs.length > 0 && (
            <ul className={styles.list} aria-label={`History of ${automation.name}`}>
              {runs.map((r) => (
                <li key={r.id}>
                  <span>
                    {stateName(r.from_state_id)} → {stateName(r.to_state_id)}
                    {r.reason ? ` (${r.reason})` : ""}
                  </span>
                  <span className={styles.muted}>
                    {memberName(orgMembers, r.actor_user_id)} · {new Date(r.occurred_at).toLocaleString(dateLocale())}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <button
          type="button"
          className={styles.secondary}
          disabled={busy || states.length === 0}
          onClick={() => void run(() => api.work.enrollTask(automation.id, taskId), "Could not start the automation.")}
        >
          <T>Start this automation</T>
        </button>
      )}
    </div>
  );
}
