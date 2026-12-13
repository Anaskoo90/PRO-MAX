import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import type { Board, BoardCard, Sprint, Task } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { T, tr } from "../i18n/I18n";
import styles from "../pages/Work.module.css";
import { errorMessage, useLoad } from "./workUtils";

interface SprintView {
  sprint: Sprint;
  velocity: number | null;
  remaining: number | null;
}

interface PageData {
  board: Board | null;
  sprints: SprintView[];
  cards: BoardCard[];
  tasks: Map<string, Task>;
}

async function load(projectId: string): Promise<PageData> {
  const [boards, tasks] = await Promise.all([api.work.listBoards(projectId), api.work.listTasks(projectId)]);
  const board = boards.find((b) => b.status === "active") ?? null;
  if (!board) return { board: null, sprints: [], cards: [], tasks: new Map() };
  const [sprints, cards] = await Promise.all([api.work.listSprints(board.id), api.work.listCards(board.id)]);
  const views = await Promise.all(
    sprints.map(async (sprint): Promise<SprintView> => {
      let velocity: number | null = null;
      let remaining: number | null = null;
      if (sprint.status === "completed") velocity = (await api.work.sprintVelocity(sprint.id)).velocity;
      if (sprint.status === "active") {
        const burndown = await api.work.sprintBurndown(sprint.id);
        const last = burndown.snapshots[burndown.snapshots.length - 1];
        remaining = last ? last.remaining_points : null;
      }
      return { sprint, velocity, remaining };
    }),
  );
  return { board, sprints: views, cards, tasks: new Map(tasks.map((t) => [t.id, t])) };
}

const ORDER: Record<string, number> = { active: 0, planned: 1, completed: 2, cancelled: 3 };

/** Sprints: plan (add tasks and estimates), start, follow (remaining points), complete (velocity). */
export function SprintsPage() {
  const { projectId = "" } = useParams();
  const { value, error, isLoading, reload } = useLoad(() => load(projectId), [projectId], "Failed to load sprints.");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [goal, setGoal] = useState("");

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

  if (isLoading && !value) return <LoadingState label="Loading sprints…" />;
  if (error) return <ErrorState message={error} onRetry={reload} />;
  if (!value) return null;
  const { board, sprints, cards, tasks } = value;
  const unplanned = cards.filter((c) => !c.sprint_id && tasks.get(c.task_id) && !tasks.get(c.task_id)?.is_archived);
  const title = (card: BoardCard) => tasks.get(card.task_id)?.title ?? "";

  function create(event: FormEvent) {
    event.preventDefault();
    if (!board || !name.trim()) return;
    void run(async () => {
      await api.work.createSprint(board.id, { name: name.trim(), goal: goal.trim() });
      setName("");
      setGoal("");
    }, "Could not create the sprint.");
  }

  return (
    <div>
      <p>
        <Link to={`/projects/${projectId}`}>{tr("← Back to project")}</Link>
      </p>
      <div className={styles.header}>
        <h1>
          <T>Sprints</T>
        </h1>
        <span className={styles.muted}>
          <T>Plan a short period of work, follow what is left, and see how much the team finished.</T>
        </span>
      </div>
      {actionError && <ErrorState message={actionError} />}
      {!board && <EmptyState message="This project has no board yet." />}
      {board && (
        <form className={styles.form} aria-label="Create sprint" onSubmit={create}>
          <label>
            <T>Sprint name</T>
            <input aria-label="Sprint name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
          </label>
          <label>
            <T>Goal</T>
            <input aria-label="Sprint goal" value={goal} onChange={(e) => setGoal(e.target.value)} maxLength={500} />
          </label>
          <button type="submit" aria-busy={busy || undefined} disabled={busy || !name.trim()}>
            <T>Create sprint</T>
          </button>
        </form>
      )}
      {board && sprints.length === 0 && <EmptyState message="No sprints yet." />}
      {[...sprints]
        .sort((a, b) => (ORDER[a.sprint.status] ?? 9) - (ORDER[b.sprint.status] ?? 9))
        .map(({ sprint, velocity, remaining }) => {
          const inSprint = cards.filter((c) => c.sprint_id === sprint.id);
          const points = inSprint.reduce((sum, c) => sum + (c.estimate_value ?? 0), 0);
          const editable = sprint.status === "planned" || sprint.status === "active";
          return (
            <section key={sprint.id} className={styles.section} aria-label={`Sprint ${sprint.name}`}>
              <div className={styles.header}>
                <h2>{sprint.name}</h2>
                <span className={styles.badge}>{tr(`sprint_${sprint.status}`)}</span>
              </div>
              {sprint.goal && <p className={styles.muted}>{sprint.goal}</p>}
              <p>
                {tr("Tasks")}: {inSprint.length} · {tr("Points")}: {points}
                {remaining !== null && ` · ${tr("Remaining points")}: ${remaining}`}
                {velocity !== null && ` · ${tr("Velocity")}: ${velocity}`}
              </p>
              {inSprint.length > 0 && (
                <ul className={styles.list} aria-label={`Tasks in ${sprint.name}`}>
                  {inSprint.map((card) => (
                    <li key={card.id}>
                      <Link to={`/tasks/${card.task_id}`}>{title(card)}</Link>
                      <span>
                        {editable ? (
                          <input
                            aria-label={`Points for ${title(card)}`}
                            type="number"
                            min={0}
                            max={999}
                            defaultValue={card.estimate_value ?? ""}
                            style={{ width: 70 }}
                            onBlur={(e) => {
                              const v = Number(e.target.value);
                              if (e.target.value !== "" && v !== card.estimate_value) {
                                void run(() => api.work.setEstimate(card.id, v), "Could not save the points.");
                              }
                            }}
                          />
                        ) : (
                          <span className={styles.muted}>{card.estimate_value ?? 0}</span>
                        )}{" "}
                        {editable && (
                          <button
                            type="button"
                            className={`danger ${styles.secondary}`}
                            disabled={busy}
                            onClick={() => void run(() => api.work.removeFromSprint(card.id), "Could not remove the task.")}
                          >
                            <T>Remove</T>
                          </button>
                        )}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {editable && unplanned.length > 0 && (
                <form
                  className={styles.form}
                  aria-label={`Add task to ${sprint.name}`}
                  onSubmit={(e) => {
                    e.preventDefault();
                    const cardId = String(new FormData(e.currentTarget).get("card") ?? "");
                    if (cardId) void run(() => api.work.assignToSprint(cardId, sprint.id), "Could not add the task.");
                  }}
                >
                  <label>
                    <T>Add a task</T>
                    <select name="card" aria-label={`Task for ${sprint.name}`} defaultValue="">
                      <option value="">{tr("Choose a task…")}</option>
                      {unplanned.map((c) => (
                        <option key={c.id} value={c.id}>
                          {title(c)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <button type="submit" aria-busy={busy || undefined} disabled={busy}>
                    <T>Add to sprint</T>
                  </button>
                </form>
              )}
              <p>
                {sprint.status === "planned" && (
                  <button
                    type="button"
                    className={styles.button}
                    disabled={busy || sprints.some((s) => s.sprint.status === "active")}
                    onClick={() => void run(() => api.work.startSprint(sprint.id), "Could not start the sprint.")}
                  >
                    <T>Start sprint</T>
                  </button>
                )}{" "}
                {sprint.status === "active" && (
                  <button
                    type="button"
                    className={styles.button}
                    disabled={busy}
                    onClick={() => void run(() => api.work.completeSprint(sprint.id), "Could not complete the sprint.")}
                  >
                    <T>Complete sprint</T>
                  </button>
                )}{" "}
                {editable && (
                  <button
                    type="button"
                    className={styles.secondary}
                    disabled={busy}
                    onClick={() => {
                      if (window.confirm(tr("Cancel this sprint?"))) {
                        void run(() => api.work.cancelSprint(sprint.id), "Could not cancel the sprint.");
                      }
                    }}
                  >
                    <T>Cancel sprint</T>
                  </button>
                )}
              </p>
            </section>
          );
        })}
    </div>
  );
}
