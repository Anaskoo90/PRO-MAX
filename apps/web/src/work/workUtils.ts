import { useCallback, useEffect, useState } from "react";
import { ApiRequestError, SIMPLE_WORKFLOW_STATUSES, STATUS_LABELS, type Project, type UserProfile } from "@guilddesk/api-client";
import { api } from "../api/apiClient";

export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiRequestError ? err.message : fallback;
}

/** Turns a name into a URL-safe slug, with a short random suffix so it stays unique. */
export function slugify(name: string): string {
  const base = name
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40);
  return `${base || "workspace"}-${Math.random().toString(36).slice(2, 6)}`;
}

/** Active members of the organization, for pickers (first 100). */
export function useOrgMembers(orgId: string | undefined): UserProfile[] {
  const [members, setMembers] = useState<UserProfile[]>([]);
  useEffect(() => {
    if (!orgId) return;
    let cancelled = false;
    api.organizations
      .searchMembers(orgId, { page_size: 100, status: "active" })
      .then((result) => {
        if (!cancelled) setMembers(result.data);
      })
      .catch(() => {
        if (!cancelled) setMembers([]);
      });
    return () => {
      cancelled = true;
    };
  }, [orgId]);
  return members;
}

/** Loads data with a loader function; `reload()` runs it again. */
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[], fallbackError: string) {
  const [value, setValue] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [token, setToken] = useState(0);
  const reload = useCallback(() => setToken((t) => t + 1), []);

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    setError(null);
    loader()
      .then((result) => {
        if (!cancelled) setValue(result);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorMessage(err, fallbackError));
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, token]);

  return { value, error, isLoading, reload, setValue };
}

export function memberName(members: UserProfile[], userId: string): string {
  const member = members.find((m) => m.id === userId);
  return member ? member.display_name || member.email : "Unknown member";
}

/** Creates a project ready to use: a simple Kanban workflow and a board with one column per status. */
export async function createReadyProject(workspaceId: string, name: string): Promise<Project> {
  const project = await api.work.createProject(workspaceId, name);
  await api.work.setSimpleProjectWorkflow(project.id);
  const board = await api.work.createBoard(project.id, "Board");
  for (const status of SIMPLE_WORKFLOW_STATUSES) {
    await api.work.createColumn(board.id, STATUS_LABELS[status], status);
  }
  return project;
}

