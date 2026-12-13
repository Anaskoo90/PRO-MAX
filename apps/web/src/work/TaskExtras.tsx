import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { Label, Task } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { ErrorState } from "../components/AsyncState";
import { T, tr } from "../i18n/I18n";
import styles from "../pages/Work.module.css";
import { errorMessage, useLoad } from "./workUtils";

const LABEL_COLORS = ["#E5484D", "#F76B15", "#FFC53D", "#30A46C", "#0090FF", "#8E4EC6", "#687076"];

interface ExtrasData {
  projectLabels: Label[];
  labels: Label[];
  subtasks: Task[];
  blockedBy: Task[];
  projectTasks: Task[];
}

/** Labels, subtasks and "blocked by" for a task, plus archive/restore. */
export function TaskExtras({ task, canManage, onChanged }: { task: Task; canManage: boolean; onChanged: () => void }) {
  const navigate = useNavigate();
  const { value, error, reload } = useLoad<ExtrasData>(
    async () => {
      const [projectLabels, labels, subtasks, blockedBy, projectTasks] = await Promise.all([
        api.work.listLabels(task.project_id),
        api.work.taskLabels(task.id),
        api.work.subtasks(task.id),
        api.work.blockedBy(task.id),
        api.work.listTasks(task.project_id),
      ]);
      return { projectLabels, labels, subtasks, blockedBy, projectTasks };
    },
    [task.id],
    "Failed to load labels and related tasks.",
  );
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [newLabel, setNewLabel] = useState("");
  const [labelColor, setLabelColor] = useState(LABEL_COLORS[0]);
  const [attachId, setAttachId] = useState("");
  const [subtaskTitle, setSubtaskTitle] = useState("");
  const [blockerId, setBlockerId] = useState("");

  async function run(action: () => Promise<unknown>, fallback: string, alsoTask = false) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reload();
      if (alsoTask) onChanged();
    } catch (err) {
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  if (error) return <ErrorState message={error} onRetry={reload} />;
  if (!value) return null;
  const attachable = value.projectLabels.filter((l) => !value.labels.some((x) => x.id === l.id));
  const blockerOptions = value.projectTasks.filter(
    (t) => t.id !== task.id && !t.is_archived && !value.blockedBy.some((b) => b.id === t.id),
  );

  function createAndAttach(event: FormEvent) {
    event.preventDefault();
    if (!newLabel.trim()) return;
    void run(async () => {
      const label = await api.work.createLabel(task.project_id, newLabel.trim(), labelColor);
      await api.work.attachLabel(task.id, label.id);
      setNewLabel("");
    }, "Could not create the label.");
  }

  function addSubtask(event: FormEvent) {
    event.preventDefault();
    if (!subtaskTitle.trim()) return;
    void run(async () => {
      const child = await api.work.createTask(task.project_id, { title: subtaskTitle.trim() });
      await api.work.setParent(child.id, task.id);
      setSubtaskTitle("");
    }, "Could not add the subtask.");
  }

  return (
    <>
      {actionError && <ErrorState message={actionError} />}
      <div className={styles.grid2}>
        <section className={styles.section} aria-label="Labels">
          <h2>
            <T>Labels</T>
          </h2>
          {value.labels.length === 0 ? (
            <p className={styles.muted}>
              <T>No labels.</T>
            </p>
          ) : (
            <p>
              {value.labels.map((l) => (
                <span key={l.id} className={styles.badge} style={{ borderColor: l.color, color: l.color, marginInlineEnd: 6 }}>
                  {l.name}
                  {canManage && (
                    <button
                      type="button"
                      aria-label={`Remove label ${l.name}`}
                      className={`danger ${styles.linkButton}`}
                      disabled={busy}
                      onClick={() => void run(() => api.work.detachLabel(task.id, l.id), "Could not remove the label.")}
                    >
                      ×
                    </button>
                  )}
                </span>
              ))}
            </p>
          )}
          {canManage && attachable.length > 0 && (
            <form
              className={styles.form}
              aria-label="Add existing label"
              onSubmit={(e) => {
                e.preventDefault();
                if (attachId) void run(() => api.work.attachLabel(task.id, attachId).then(() => setAttachId("")), "Could not add the label.");
              }}
            >
              <label>
                <T>Existing label</T>
                <select aria-label="Existing label" value={attachId} onChange={(e) => setAttachId(e.target.value)}>
                  <option value="">{tr("Choose…")}</option>
                  {attachable.map((l) => (
                    <option key={l.id} value={l.id}>
                      {l.name}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" aria-busy={busy || undefined} disabled={busy || !attachId}>
                <T>Add label</T>
              </button>
            </form>
          )}
          {canManage && (
            <form className={styles.form} aria-label="Create label" onSubmit={createAndAttach}>
              <label>
                <T>New label</T>
                <input aria-label="New label" value={newLabel} onChange={(e) => setNewLabel(e.target.value)} maxLength={100} />
              </label>
              <label>
                <T>Color</T>
                <select aria-label="Label color" value={labelColor} onChange={(e) => setLabelColor(e.target.value)}>
                  {LABEL_COLORS.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" aria-busy={busy || undefined} disabled={busy || !newLabel.trim()}>
                <T>Create label</T>
              </button>
            </form>
          )}
        </section>

        <section className={styles.section} aria-label="Blocked by">
          <h2>
            <T>Blocked by</T>
          </h2>
          {value.blockedBy.length === 0 ? (
            <p className={styles.muted}>
              <T>Nothing blocks this task.</T>
            </p>
          ) : (
            <ul className={styles.list}>
              {value.blockedBy.map((b) => (
                <li key={b.id}>
                  <Link to={`/tasks/${b.id}`}>{b.title}</Link>
                  <span>
                    <span className={styles.badge}>{b.status === "done" ? tr("Done") : tr("Not done")}</span>{" "}
                    {canManage && (
                      <button
                        type="button"
                        className={`danger ${styles.secondary}`}
                        disabled={busy}
                        onClick={() => void run(() => api.work.removeDependency(task.id, b.id), "Could not remove it.")}
                      >
                        <T>Remove</T>
                      </button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {canManage && blockerOptions.length > 0 && (
            <form
              className={styles.form}
              aria-label="Add blocker"
              onSubmit={(e) => {
                e.preventDefault();
                if (blockerId) void run(() => api.work.addDependency(task.id, blockerId).then(() => setBlockerId("")), "Could not add it.");
              }}
            >
              <label>
                <T>Waits for</T>
                <select aria-label="Waits for" value={blockerId} onChange={(e) => setBlockerId(e.target.value)}>
                  <option value="">{tr("Choose a task…")}</option>
                  {blockerOptions.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.title}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" aria-busy={busy || undefined} disabled={busy || !blockerId}>
                <T>Add</T>
              </button>
            </form>
          )}
        </section>
      </div>

      <section className={styles.section} aria-label="Subtasks">
        <h2>
          <T>Subtasks</T>
        </h2>
        {value.subtasks.length === 0 ? (
          <p className={styles.muted}>
            <T>No subtasks.</T>
          </p>
        ) : (
          <ul className={styles.list}>
            {value.subtasks.map((s) => (
              <li key={s.id}>
                <Link to={`/tasks/${s.id}`}>{s.title}</Link>
                <span className={styles.badge}>{tr(s.status === "done" ? "Done" : s.status === "todo" ? "To do" : s.status === "in_progress" ? "In progress" : s.status)}</span>
              </li>
            ))}
          </ul>
        )}
        {canManage && (
          <form className={styles.form} aria-label="Add subtask" onSubmit={addSubtask}>
            <label>
              <T>New subtask</T>
              <input aria-label="New subtask" value={subtaskTitle} onChange={(e) => setSubtaskTitle(e.target.value)} maxLength={300} />
            </label>
            <button type="submit" aria-busy={busy || undefined} disabled={busy || !subtaskTitle.trim()}>
              <T>Add subtask</T>
            </button>
          </form>
        )}
        {canManage && (
          <p>
            {task.is_archived ? (
              <button
                type="button"
                className={styles.secondary}
                disabled={busy}
                onClick={() => void run(() => api.work.restoreTask(task.id), "Could not restore the task.", true)}
              >
                <T>Restore task</T>
              </button>
            ) : (
              <button
                type="button"
                className={`danger ${styles.secondary}`}
                disabled={busy}
                onClick={() => {
                  if (window.confirm(tr("Archive this task? It leaves the board; you can restore it later."))) {
                    void run(async () => {
                      await api.work.archiveTask(task.id);
                      navigate(`/projects/${task.project_id}`);
                    }, "Could not archive the task.");
                  }
                }}
              >
                <T>Archive task</T>
              </button>
            )}
          </p>
        )}
      </section>
    </>
  );
}
