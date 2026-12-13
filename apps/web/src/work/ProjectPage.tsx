import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ApiRequestError,
  PRIORITIES,
  SIMPLE_WORKFLOW_STATUSES,
  STATUS_LABELS,
  type Board,
  type BoardCard,
  type BoardColumn,
  type Project,
  type ProjectMember,
  type SwimlaneGroup,
  type Task,
} from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad, useOrgMembers } from "./workUtils";
import { T, tr } from "../i18n/I18n";

interface ProjectView {
  project: Project;
  members: ProjectMember[];
  board: Board | null;
  columns: BoardColumn[];
  cards: BoardCard[];
  tasks: Task[];
  groups: SwimlaneGroup[] | null;
}

async function loadProject(projectId: string): Promise<ProjectView> {
  const [project, members] = await Promise.all([api.work.getProject(projectId), api.work.listProjectMembers(projectId)]);
  let boards: Board[] = [];
  let tasks: Task[] = [];
  try {
    [boards, tasks] = await Promise.all([api.work.listBoards(projectId), api.work.listTasks(projectId)]);
  } catch (err) {
    // An invited (not yet accepted) member can see the project but not its work.
    if (!(err instanceof ApiRequestError && err.status === 403)) throw err;
  }
  const board = boards.find((b) => b.status === "active") ?? null;
  const [columns, cards] = board
    ? await Promise.all([api.work.listColumns(board.id), api.work.listCards(board.id)])
    : [[], []];
  const strategy = board?.swimlane_strategy ?? "none";
  let groups = board && strategy !== "none" && strategy !== "custom" ? await api.work.swimlaneGroups(board.id) : null;
  if (groups && strategy === "label") {
    // Label lanes come keyed by label id: show the label's name.
    const labels = await api.work.listLabels(projectId);
    groups = groups.map((g) => ({ ...g, label: labels.find((l) => l.id === g.key)?.name ?? g.label }));
  }
  return {
    groups,
    project,
    members,
    board,
    columns: [...columns].sort((a, b) => a.position - b.position),
    cards,
    tasks: tasks.filter((t) => !t.is_archived),
  };
}

export function ProjectPage() {
  const { projectId = "" } = useParams();
  const { user } = useAuth();
  const orgMembers = useOrgMembers(user?.org_id);
  const { value, error, isLoading, reload } = useLoad(() => loadProject(projectId), [projectId], "Failed to load the project.");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [priority, setPriority] = useState("medium");
  const [inviteId, setInviteId] = useState("");
  const [dragOver, setDragOver] = useState<string | null>(null);

  async function run(action: () => Promise<void>, fallback: string) {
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

  if (isLoading && !value) return <LoadingState label="Loading project…" />;
  if (error) {
    return error.toLowerCase().includes("not found") || error.toLowerCase().includes("not accessible") ? (
      <div>
        <h1><T>Project not found</T></h1>
        <p>
          <Link to="/work"><T>Back to Work</T></Link>
        </p>
      </div>
    ) : (
      <ErrorState message={error} onRetry={reload} />
    );
  }
  if (!value) return null;

  const { project, members, board, columns, cards, tasks, groups } = value;
  const me = members.find((m) => m.user_id === user?.id);
  const isActiveMember = me?.status === "active";
  const taskById = new Map(tasks.map((t) => [t.id, t]));
  const cardByTask = new Map(cards.map((c) => [c.task_id, c]));
  const offBoard = tasks.filter((t) => !cardByTask.has(t.id));
  const firstColumn = columns[0] ?? null;
  const inviteOptions = orgMembers.filter((m) => !members.some((pm) => pm.user_id === m.id));

  function renderBoard(inLane: (cardId: string) => boolean, laneLabel?: string) {
    return (
          <div className={styles.board} aria-label={laneLabel ? `Board ${laneLabel}` : "Board"}>
            {columns.map((column) => {
              const columnCards = cards
                .filter((c) => c.column_id === column.id && inLane(c.id))
                .sort((a, b) => a.position - b.position);
              return (
                <section
                  key={column.id}
                  className={styles.column}
                  aria-label={`Column ${column.name}`}
                  data-drop-target={dragOver === column.id ? "true" : undefined}
                  onDragOver={(e) => {
                    if (!isActiveMember || !e.dataTransfer.types.includes("application/x-guilddesk-card")) return;
                    e.preventDefault();
                    e.dataTransfer.dropEffect = "move";
                    setDragOver(column.id);
                  }}
                  onDragLeave={() => setDragOver((current) => (current === column.id ? null : current))}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragOver(null);
                    const cardId = e.dataTransfer.getData("application/x-guilddesk-card");
                    const card = cards.find((c) => c.id === cardId);
                    if (card && card.column_id !== column.id) {
                      void run(() => api.work.moveCard(card.id, column.id).then(() => undefined), "Could not move the task.");
                    }
                  }}
                >
                  <h3>
                    {tr(column.name)}{" "}
                    <span className={styles.muted}>
                      {columnCards.length}
                      {column.wip_limit ? ` / ${column.wip_limit}` : ""}
                    </span>
                  </h3>
                  {isActiveMember && (
                    <details>
                      <summary className={styles.muted}>{tr("Column settings")}</summary>
                      <form
                        className={styles.form}
                        aria-label={`Settings of column ${column.name}`}
                        onSubmit={(e) => {
                          e.preventDefault();
                          const form = new FormData(e.currentTarget);
                          const name = String(form.get("name") ?? "").trim();
                          const wip = String(form.get("wip") ?? "").trim();
                          void run(async () => {
                            if (name && name !== column.name) await api.work.renameColumn(column.id, name);
                            await api.work.setWipLimit(column.id, wip ? Number(wip) : null);
                          }, "Could not save the column.");
                        }}
                      >
                        <label>
                          {tr("Column name")}
                          <input name="name" defaultValue={column.name} maxLength={100} />
                        </label>
                        <label>
                          {tr("Limit (WIP)")}
                          <input name="wip" type="number" min={1} max={999} defaultValue={column.wip_limit ?? ""} />
                        </label>
                        <button type="submit" aria-busy={busy || undefined} disabled={busy}>
                          {tr("Save column")}
                        </button>
                        <button
                          type="button"
                          className={`danger ${styles.secondary}`}
                          disabled={busy || columnCards.length > 0}
                          title={columnCards.length > 0 ? tr("Move its tasks out first") : undefined}
                          onClick={() => {
                            if (window.confirm(tr("Delete this column?"))) {
                              void run(() => api.work.deleteColumn(column.id), "Could not delete the column.");
                            }
                          }}
                        >
                          {tr("Delete column")}
                        </button>
                      </form>
                    </details>
                  )}
                  {columnCards.map((card) => {
                    const task = taskById.get(card.task_id);
                    if (!task) return null;
                    return (
                      <article
                        key={card.id}
                        className={styles.card}
                        aria-label={`Task ${task.title}`}
                        draggable={isActiveMember && !busy}
                        onDragStart={(e) => {
                          e.dataTransfer.setData("application/x-guilddesk-card", card.id);
                          e.dataTransfer.effectAllowed = "move";
                        }}
                      >
                        <Link to={`/tasks/${task.id}`}>{task.title}</Link>
                        <span>
                          <span className={`${styles.badge} ${styles[`priority_${task.priority}`] ?? ""}`}>{tr(task.priority)}</span>
                        </span>
                        {isActiveMember && (
                          <label className={styles.muted}>
                            {tr("Move to")}{" "}
                            <select
                              className={styles.inlineSelect}
                              aria-label={`Move ${task.title}`}
                              value={column.id}
                              disabled={busy}
                              onChange={(e) =>
                                void run(() => api.work.moveCard(card.id, e.target.value).then(() => undefined), "Could not move the task.")
                              }
                            >
                              {columns.map((c) => (
                                <option key={c.id} value={c.id}>
                                  {tr(c.name)}
                                </option>
                              ))}
                            </select>
                          </label>
                        )}
                      </article>
                    );
                  })}
                </section>
              );
            })}
          </div>
    );
  }

  function createTask(event: FormEvent) {
    event.preventDefault();
    const text = title.trim();
    if (!text) return;
    void run(async () => {
      const task = await api.work.createTask(project.id, { title: text, priority });
      if (board) await api.work.addCard(board.id, task.id, firstColumn?.id ?? null);
      setTitle("");
    }, "Could not create the task.");
  }

  function setUpBoard() {
    void run(async () => {
      let statuses: string[];
      try {
        statuses = (await api.work.getProjectWorkflow(project.id)).statuses;
      } catch {
        statuses = (await api.work.setSimpleProjectWorkflow(project.id)).statuses;
      }
      const created = await api.work.createBoard(project.id, "Board");
      for (const status of statuses.length ? statuses : [...SIMPLE_WORKFLOW_STATUSES]) {
        await api.work.createColumn(created.id, STATUS_LABELS[status] ?? status, status);
      }
    }, "Could not set up the board.");
  }

  return (
    <div>
      <div className={styles.header}>
        <h1>{project.name}</h1>
        <span>
          <Link to={`/projects/${project.id}/automations`}><T>Automations</T></Link> · <Link to={`/projects/${project.id}/sprints`}><T>Sprints</T></Link> · <Link to="/work"><T>All projects</T></Link>
        </span>
      </div>
      {project.description && <p className={styles.muted}>{project.description}</p>}

      {me?.status === "invited" && (
        <div className={styles.notice} role="status">
          You're invited to this project.{" "}
          <button
            type="button"
            className={styles.button}
            disabled={busy}
            onClick={() => void run(() => api.work.acceptProjectInvitation(project.id).then(() => undefined), "Could not accept.")}
          >
            <T>Accept invitation</T>
          </button>
        </div>
      )}
      {actionError && <ErrorState message={actionError} />}

      {isActiveMember && (
        <form className={styles.form} onSubmit={createTask} aria-label="Create task">
          <label>
            <T>New task</T>
            <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} placeholder={tr("What needs doing?")} />
          </label>
          <label>
            <T>Priority</T>
            <select value={priority} onChange={(e) => setPriority(e.target.value)}>
              {PRIORITIES.map((p) => (
                <option key={p} value={p}>
                  {tr(p)}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" aria-busy={busy || undefined} disabled={busy || !title.trim()}>
            <T>Add task</T>
          </button>
        </form>
      )}

      {board && isActiveMember && (
        <div className={styles.form}>
          <label>
            {tr("Group rows by")}
            <select
              aria-label="Group rows by"
              value={board.swimlane_strategy === "custom" ? "none" : (board.swimlane_strategy ?? "none")}
              disabled={busy}
              onChange={(e) =>
                void run(() => api.work.setSwimlaneStrategy(board.id, e.target.value).then(() => undefined), "Could not change the grouping.")
              }
            >
              {["none", "assignee", "priority", "label"].map((v) => (
                <option key={v} value={v}>
                  {tr(`group_${v}`)}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {board ? (
        groups && groups.length > 0 ? (
          <div aria-label="Swimlanes">
            {groups.map((g) => (
              <section key={g.key} aria-label={`Swimlane ${g.label}`}>
                <h3>
                  {board?.swimlane_strategy === "assignee" && g.key !== "unassigned"
                    ? memberName(orgMembers, g.key)
                    : tr(g.label)}
                </h3>
                {renderBoard((id) => g.card_ids.includes(id), g.label)}
              </section>
            ))}
          </div>
        ) : (
          renderBoard(() => true)
        )
      ) : (
        isActiveMember && (
          <div className={styles.notice}>
            This project has no board yet.{" "}
            <button type="button" className={styles.button} disabled={busy} onClick={setUpBoard}>
              <T>Set up board</T>
            </button>
          </div>
        )
      )}

      {offBoard.length > 0 && (
        <section className={styles.section} aria-label="Tasks not on the board">
          <h2><T>Not on the board</T></h2>
          <ul className={styles.list}>
            {offBoard.map((task) => (
              <li key={task.id}>
                <Link to={`/tasks/${task.id}`}>{task.title}</Link>
                {board && isActiveMember && (
                  <button
                    type="button"
                    className={styles.secondary}
                    disabled={busy}
                    onClick={() =>
                      void run(() => api.work.addCard(board.id, task.id, firstColumn?.id ?? null).then(() => undefined), "Could not add the task.")
                    }
                  >
                    <T>Add to board</T>
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className={styles.section} aria-label="Project members">
        <h2><T>Members</T></h2>
        <ul className={styles.list}>
          {members.map((m) => (
            <li key={m.id}>
              <span>{memberName(orgMembers, m.user_id)}</span>
              <span className={styles.muted}>
                {tr(m.role)}
                {m.status !== "active" ? ` (${tr(m.status)})` : ""}
              </span>
            </li>
          ))}
        </ul>
        {isActiveMember && inviteOptions.length > 0 && (
          <form
            className={styles.form}
            aria-label="Invite to project"
            onSubmit={(event) => {
              event.preventDefault();
              const member = inviteOptions.find((m) => m.id === inviteId);
              if (!member) return;
              void run(async () => {
                await api.work.inviteProjectMember(project.id, member.email);
                setInviteId("");
              }, "Could not invite the member.");
            }}
          >
            <label>
              <T>Invite a teammate</T>
              <select value={inviteId} onChange={(e) => setInviteId(e.target.value)}>
                <option value="">{tr("Choose a member…")}</option>
                {inviteOptions.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.display_name || m.email}
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" aria-busy={busy || undefined} disabled={busy || !inviteId}>
              <T>Invite</T>
            </button>
          </form>
        )}
      </section>
    </div>
  );
}
