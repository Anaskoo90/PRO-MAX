import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { Project, Workspace } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import styles from "../pages/Work.module.css";
import { createReadyProject, errorMessage, slugify, useLoad, useOrgMembers } from "./workUtils";
import { T, tr } from "../i18n/I18n";

interface WorkspaceWithProjects {
  workspace: Workspace;
  projects: Project[];
}

export function WorkPage() {
  const { user } = useAuth();
  const orgId = user?.org_id;
  const navigate = useNavigate();
  const members = useOrgMembers(orgId);
  const [workspaceName, setWorkspaceName] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const { value, error, isLoading, reload } = useLoad<WorkspaceWithProjects[]>(
    async () => {
      if (!orgId) return [];
      const workspaces = (await api.work.listWorkspaces(orgId)).filter((w) => w.status === "active");
      return Promise.all(
        workspaces.map(async (workspace) => ({
          workspace,
          projects: (await api.work.listProjects(workspace.id)).filter((p) => !p.archived_at),
        })),
      );
    },
    [orgId],
    "Failed to load workspaces.",
  );

  async function run(action: () => Promise<void>, fallback: string) {
    setBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  function createWorkspace(event: FormEvent) {
    event.preventDefault();
    const name = workspaceName.trim();
    if (!name) return;
    void run(async () => {
      await api.work.createWorkspace(name, slugify(name));
      setWorkspaceName("");
      reload();
    }, "Could not create the workspace.");
  }

  return (
    <div>
      <div className={styles.header}>
        <h1><T>Work</T></h1>
        <span className={styles.muted}><T>Workspaces group projects. Each project has a board and tasks.</T></span>
      </div>

      <form className={styles.form} onSubmit={createWorkspace} aria-label="Create workspace">
        <label>
          <T>Workspace name</T>
          <input value={workspaceName} onChange={(e) => setWorkspaceName(e.target.value)} maxLength={200} />
        </label>
        <button type="submit" aria-busy={busy || undefined} disabled={busy || !workspaceName.trim()}>
          <T>Create workspace</T>
        </button>
      </form>

      {actionError && <ErrorState message={actionError} />}
      {notice && (
        <p className={styles.notice} role="status">
          {notice}
        </p>
      )}

      {isLoading && <LoadingState label="Loading workspaces…" />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {!isLoading && !error && value?.length === 0 && (
        <EmptyState message="No workspaces yet. Create one to start a project." />
      )}

      {value?.map(({ workspace, projects }) => (
        <WorkspaceSection
          key={workspace.id}
          workspace={workspace}
          projects={projects}
          busy={busy}
          memberOptions={members.filter((m) => m.id !== user?.id)}
          onCreateProject={(name) =>
            run(async () => {
              const project = await createReadyProject(workspace.id, name);
              navigate(`/projects/${project.id}`);
            }, "Could not create the project.")
          }
          onArchive={(projectId) =>
            run(async () => {
              await api.work.archiveProject(projectId);
              reload();
            }, "Could not archive the project.")
          }
          onAddMember={(userId, label) =>
            run(async () => {
              await api.work.addWorkspaceMember(workspace.id, userId);
              setNotice(`${label} can now see the projects in ${workspace.name}.`);
            }, "Could not add the member to the workspace.")
          }
        />
      ))}
    </div>
  );
}

function WorkspaceSection(props: {
  workspace: Workspace;
  projects: Project[];
  busy: boolean;
  memberOptions: { id: string; display_name: string; email: string }[];
  onCreateProject: (name: string) => void;
  onAddMember: (userId: string, label: string) => void;
  onArchive: (projectId: string) => void;
}) {
  const { workspace, projects, busy, memberOptions } = props;
  const [projectName, setProjectName] = useState("");
  const [memberId, setMemberId] = useState("");

  return (
    <section className={styles.section} aria-label={`Workspace ${workspace.name}`}>
      <h2>{workspace.name}</h2>
      {projects.length === 0 ? (
        <p className={styles.muted}><T>No projects yet.</T></p>
      ) : (
        <ul className={styles.list} aria-label={`Projects in ${workspace.name}`}>
          {projects.map((project) => (
            <li key={project.id}>
              <Link to={`/projects/${project.id}`}>{project.name}</Link>
              <span>
                <span className={styles.badge}>{tr(project.status)}</span>{" "}
                <button
                  type="button"
                  className={`danger ${styles.secondary}`}
                  disabled={busy}
                  onClick={() => {
                    if (window.confirm(tr("Archive this project? It disappears from this list."))) props.onArchive(project.id);
                  }}
                >
                  {tr("Archive")}
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <form
        className={styles.form}
        aria-label={`Create project in ${workspace.name}`}
        onSubmit={(event) => {
          event.preventDefault();
          if (projectName.trim()) props.onCreateProject(projectName.trim());
        }}
      >
        <label>
          <T>Project name</T>
          <input value={projectName} onChange={(e) => setProjectName(e.target.value)} maxLength={200} />
        </label>
        <button type="submit" aria-busy={busy || undefined} disabled={busy || !projectName.trim()}>
          <T>Create project</T>
        </button>
      </form>
      {memberOptions.length > 0 && (
        <form
          className={styles.form}
          aria-label={`Add member to ${workspace.name}`}
          onSubmit={(event) => {
            event.preventDefault();
            const member = memberOptions.find((m) => m.id === memberId);
            if (member) props.onAddMember(member.id, member.display_name || member.email);
          }}
        >
          <label>
            <T>Give a teammate access to this workspace</T>
            <select value={memberId} onChange={(e) => setMemberId(e.target.value)}>
              <option value="">{tr("Choose a member…")}</option>
              {memberOptions.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.display_name || m.email}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" aria-busy={busy || undefined} disabled={busy || !memberId}>
            <T>Add to workspace</T>
          </button>
        </form>
      )}
    </section>
  );
}
