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
        <h1>Task not found</h1>
        <p>
          <Link to="/work">Back to Work</Link>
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
        <Link to={`/projects/${task.project_id}`}>← Back to project</Link>
      </p>
      <div className={styles.header}>
        <h1>{task.title}</h1>
        {task.is_overdue && <span className={`${styles.badge} ${styles.priority_critical}`}>Overdue</span>}
      </div>
      {actionError && <ErrorState message={actionError} />}

      <div className={styles.grid2}>
        <section className={styles.section} aria-label="Details">
          <h2>Details</h2>
          {editing ? (
            <form className={styles.form} onSubmit={saveDetails} aria-label="Edit task">
              <label>
                Title
                <input
                  value={editing.title}
                  onChange={(e) => setEditing({ ...editing, title: e.target.value })}
                  maxLength={300}
                />
              </label>
              <label>
                Description
                <textarea
                  value={editing.description}
                  onChange={(e) => setEditing({ ...editing, description: e.target.value })}
                />
              </label>
              <button type="submit" disabled={busy || !editing.title.trim()}>
                Save
              </button>
              <button type="button" className={styles.secondary} onClick={() => setEditing(null)}>
                Cancel
              </button>
            </form>
          ) : (
            <>
              <p>{task.description || <span className={styles.muted}>No description.</span>}</p>
              <button
                type="button"
                className={styles.secondary}
                onClick={() => setEditing({ title: task.title, description: task.description })}
              >
                Edit
              </button>
            </>
          )}
          <div className={styles.form}>
            <label>
              Status
              <select
                aria-label="Status"
                value={task.status}
                disabled={busy}
                onChange={(e) => void run(() => api.work.changeTaskStatus(task.id, e.target.value), "Could not change the status.")}
              >
                {statusOptions.map((s) => (
                  <option key={s} value={s}>
                    {STATUS_LABELS[s] ?? s}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Priority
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
                    {p}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Due date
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
          <h2>Assignees</h2>
          {assignments.length === 0 ? (
            <p className={styles.muted}>Nobody is assigned.</p>
          ) : (
            <ul className={styles.list}>
              {assignments.map((a) => (
                <li key={a.id}>
                  <span>{memberName(orgMembers, a.user_id)}</span>
                  <button
                    type="button"
                    className={styles.secondary}
                    disabled={busy}
                    onClick={() => void run(() => api.work.unassignTask(task.id, a.user_id), "Could not remove the assignee.")}
                  >
                    Remove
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
                Assign to
                <select value={assigneeId} onChange={(e) => setAssigneeId(e.target.value)}>
                  <option value="">Choose a project member…</option>
                  {assignable.map((m) => (
                    <option key={m.user_id} value={m.user_id}>
                      {memberName(orgMembers, m.user_id)}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" disabled={busy || !assigneeId}>
                Assign
              </button>
            </form>
          )}
        </section>
      </div>

      <TaskComments
        taskId={task.id}
        currentUserId={user?.id}
        members={members}
        orgMembers={orgMembers}
        canModerate={members.some((m) => m.user_id === user?.id && m.status === "active" && ["owner", "admin", "contributor"].includes(m.role))}
      />

      <section className={styles.section} aria-label="Automations for this task">
        <h2>Automations</h2>
        {automations.length === 0 ? (
          <p className={styles.muted}>
            No automations in this project. <Link to={`/projects/${task.project_id}/automations`}>Create one</Link>.
          </p>
        ) : (
          automations.map((view) => (
            <AutomationPanel key={view.automation.id} view={view} busy={busy} orgMembers={orgMembers} run={run} taskId={task.id} />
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
          <span className={styles.badge}>Current step: {stateName(taskState.current_state_id)}</span>
          <div className={styles.form}>
            {available.map((t) => (
              <button
                key={t.id}
                type="button"
                disabled={busy}
                onClick={() => void run(() => api.work.runTransition(automation.id, taskId, t.id), `Could not run “${t.name}”.`)}
              >
                {t.name}
              </button>
            ))}
            {available.length === 0 && <span className={styles.muted}>No further steps.</span>}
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
                    {memberName(orgMembers, r.actor_user_id)} · {new Date(r.occurred_at).toLocaleString()}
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
          Start this automation
        </button>
      )}
    </div>
  );
}
