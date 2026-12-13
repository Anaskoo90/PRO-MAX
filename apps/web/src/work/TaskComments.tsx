import { useState, type FormEvent } from "react";
import type { ProjectMember, TaskComment, UserProfile } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { ErrorState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad } from "./workUtils";
import { T, dateLocale, tr } from "../i18n/I18n";

/** The team's conversation on a task: post (with @mentions that notify), edit your own,
 *  delete your own (project managers can delete any). */
export function TaskComments(props: {
  taskId: string;
  currentUserId: string | undefined;
  members: ProjectMember[];
  orgMembers: UserProfile[];
  canModerate: boolean;
}) {
  const { taskId, currentUserId, members, orgMembers, canModerate } = props;
  const { value, error, reload } = useLoad(() => api.work.listComments(taskId), [taskId], "Failed to load comments.");
  const [body, setBody] = useState("");
  const [mentions, setMentions] = useState<string[]>([]);
  const [mentionPick, setMentionPick] = useState("");
  const [editing, setEditing] = useState<{ id: string; body: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const mentionable = members.filter((m) => m.status === "active" && m.user_id !== currentUserId);
  const name = (id: string) => memberName(orgMembers, id);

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

  function addMention(userId: string) {
    if (!userId) return;
    setMentionPick("");
    if (!mentions.includes(userId)) setMentions([...mentions, userId]);
    const tag = `@${name(userId)}`;
    if (!body.includes(tag)) setBody((current) => `${current}${current && !current.endsWith(" ") ? " " : ""}${tag} `);
  }

  function post(event: FormEvent) {
    event.preventDefault();
    const text = body.trim();
    if (!text) return;
    // Only people still named in the text are notified.
    const stillMentioned = mentions.filter((id) => text.includes(`@${name(id)}`));
    void run(async () => {
      await api.work.addComment(taskId, text, stillMentioned);
      setBody("");
      setMentions([]);
    }, "Could not post the comment.");
  }

  const comments = (value ?? []).filter((c) => !c.is_deleted);
  return (
    <section className={styles.section} aria-label="Comments">
      <h2><T>Comments</T></h2>
      {error && <ErrorState message={error} onRetry={reload} />}
      {actionError && <ErrorState message={actionError} />}
      {comments.length === 0 && !error && <p className={styles.muted}><T>No comments yet.</T></p>}
      <ul className={styles.list} aria-label="Comment list">
        {comments.map((c: TaskComment) => {
          const mine = c.author_user_id === currentUserId;
          return (
            <li key={c.id} aria-label={`Comment by ${name(c.author_user_id)}`}>
              <div style={{ flex: 1 }}>
                <strong>{name(c.author_user_id)}</strong>{" "}
                <span className={styles.muted}>
                  {new Date(c.created_at).toLocaleString(dateLocale())}
                  {c.edited_at ? ` · ${tr("edited")}` : ""}
                </span>
                {editing?.id === c.id ? (
                  <form
                    className={styles.form}
                    aria-label="Edit comment"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void run(async () => {
                        await api.work.editComment(c.id, editing.body.trim());
                        setEditing(null);
                      }, "Could not save the comment.");
                    }}
                  >
                    <textarea
                      aria-label="Edited comment"
                      value={editing.body}
                      onChange={(e) => setEditing({ id: c.id, body: e.target.value })}
                      maxLength={5000}
                    />
                    <button type="submit" aria-busy={busy || undefined} disabled={busy || !editing.body.trim()}>
                      <T>Save comment</T>
                    </button>
                    <button type="button" className={styles.secondary} onClick={() => setEditing(null)}>
                      <T>Cancel</T>
                    </button>
                  </form>
                ) : (
                  <p style={{ whiteSpace: "pre-wrap", margin: "4px 0 0" }}>{c.body}</p>
                )}
              </div>
              <span>
                {mine && editing?.id !== c.id && (
                  <button type="button" className={styles.secondary} onClick={() => setEditing({ id: c.id, body: c.body })}>
                    <T>Edit comment</T>
                  </button>
                )}{" "}
                {(mine || canModerate) && (
                  <button
                    type="button"
                    className={`danger ${styles.secondary}`}
                    disabled={busy}
                    onClick={() => {
                      if (window.confirm("Delete this comment?")) {
                        void run(() => api.work.deleteComment(c.id), "Could not delete the comment.");
                      }
                    }}
                  >
                    <T>Delete comment</T>
                  </button>
                )}
              </span>
            </li>
          );
        })}
      </ul>
      <form className={styles.form} onSubmit={post} aria-label="Add comment">
        <label>
          <T>Write a comment</T>
          <textarea value={body} onChange={(e) => setBody(e.target.value)} maxLength={5000} />
        </label>
        {mentionable.length > 0 && (
          <label>
            <T>Mention</T>
            <select value={mentionPick} onChange={(e) => addMention(e.target.value)}>
              <option value="">{tr("@ someone…")}</option>
              {mentionable.map((m) => (
                <option key={m.user_id} value={m.user_id}>
                  {name(m.user_id)}
                </option>
              ))}
            </select>
          </label>
        )}
        <button type="submit" aria-busy={busy || undefined} disabled={busy || !body.trim()}>
          <T>Post comment</T>
        </button>
      </form>
    </section>
  );
}
