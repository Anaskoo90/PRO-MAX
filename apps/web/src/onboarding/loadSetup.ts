import type { UserProfile } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import type { SetupFacts } from "./setupSteps";

/** `null` instead of throwing: a fact we can't read is "unknown", never "done". */
async function attempt<T>(promise: Promise<T>): Promise<T | null> {
  try {
    return await promise;
  } catch {
    return null;
  }
}

/**
 * This person's effective permissions in the organization ("resource:action"), from their roles
 * and the roles those inherit from. Empty when the roles or the permission matrix can't be read
 * (for example a plain member without role:read): such a person doesn't see the checklist.
 */
export async function loadMyPermissions(orgId: string, userId: string): Promise<Set<string>> {
  const [mine, matrix] = await Promise.all([
    attempt(api.roles.listForMember(orgId, userId)),
    attempt(api.roles.getPermissionMatrix(orgId)),
  ]);
  const granted = new Set<string>();
  if (!mine || !matrix) return granted;
  const byId = new Map(matrix.permissions.map((p) => [p.id, `${p.resource}:${p.action}`]));
  const rolesById = new Map(matrix.roles.map((r) => [r.id, r]));
  const seen = new Set<string>();
  const queue = [...mine];
  while (queue.length > 0) {
    const role = queue.shift()!;
    if (seen.has(role.id)) continue;
    seen.add(role.id);
    for (const id of role.permission_ids) {
      const key = byId.get(id);
      if (key) granted.add(key);
    }
    const parent = role.parent_role_id ? rolesById.get(role.parent_role_id) : undefined;
    if (parent) queue.push(parent);
  }
  return granted;
}

/** Reads each setup fact from the existing APIs (no backend change, nothing stored). */
export async function loadSetupFacts(orgId: string, user: Pick<UserProfile, "status">): Promise<SetupFacts> {
  const [organization, links, members, invitations] = await Promise.all([
    attempt(api.organizations.get(orgId)),
    attempt(api.discord.listGuildLinks(orgId)),
    attempt(api.organizations.searchMembers(orgId, { page_size: 1 })),
    attempt(api.invitations.listPending(orgId)),
  ]);

  const activated = organization === null ? null : user.status === "active" && organization.status === "active";

  const activeLinks = links?.filter((link) => link.status === "active" && !link.revoked_at) ?? null;
  const discord = activeLinks === null ? null : activeLinks.length > 0;

  // Categories of every linked server; one that has a staff role completes step 3.
  let category: boolean | null = activeLinks === null ? null : false;
  let categoryIds = new Set<string>();
  if (activeLinks && activeLinks.length > 0) {
    const lists = await Promise.all(
      activeLinks.map((link) => attempt(api.ticketCategories.listForGuild(orgId, link.discord_guild_id, false))),
    );
    const read = lists.filter((list) => list !== null);
    const all = read.flat().filter((c) => c.is_active);
    categoryIds = new Set(all.map((c) => c.id));
    const withStaff = all.some((c) => c.staff_discord_role_ids.length > 0);
    category = withStaff ? true : read.length === lists.length ? false : null;
  }

  // The bot records each panel it posts (/ticket-panel-post). Panels posted before it did are
  // still recognised by a ticket opened through one of these categories (the panel is how
  // Discord members open them).
  let panel: boolean | null = category === null ? null : false;
  const panels = await attempt(api.ticketCategories.listPanels(orgId));
  if (panels !== null && panels.length > 0) {
    panel = true;
  } else if (categoryIds.size > 0) {
    const recent = await attempt(api.tickets.search(orgId, { sort: "-created_at", page_size: 100 }));
    const viaPanel = recent?.data.some((t) => t.category_id != null && categoryIds.has(t.category_id));
    panel = viaPanel ? true : panels === null || recent === null ? null : false;
  }

  let team: boolean | null = null;
  if (members !== null && members.total > 1) team = true;
  else if (invitations !== null && invitations.length > 0) team = true;
  else if (members !== null && invitations !== null) team = false;

  return { activated, discord, category, panel, team };
}
