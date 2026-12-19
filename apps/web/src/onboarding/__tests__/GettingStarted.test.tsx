import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    roles: { listForMember: vi.fn(), getPermissionMatrix: vi.fn() },
    organizations: { get: vi.fn(), searchMembers: vi.fn() },
    discord: { listGuildLinks: vi.fn() },
    ticketCategories: { listForGuild: vi.fn(), listPanels: vi.fn() },
    tickets: { search: vi.fn() },
    invitations: { listPending: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { GettingStarted } from "../GettingStarted";
import { loadMyPermissions, loadSetupFacts } from "../loadSetup";

const USER = { id: "u1", status: "active" };
const page = <T,>(data: T[], total = data.length) => ({ data, page: 1, page_size: 100, total, total_pages: 1 });
const PERMS = [
  { id: "p1", resource: "discord", action: "manage_integration", description: "" },
  { id: "p2", resource: "ticket", action: "manage_categories", description: "" },
  { id: "p3", resource: "organization", action: "invite_member", description: "" },
  { id: "p4", resource: "ticket", action: "read", description: "" },
];
const role = (id: string, permission_ids: string[], parent_role_id: string | null = null) => ({
  id, org_id: null, name: id, description: "", is_system_role: true, parent_role_id, permission_ids,
});
const OWNER = role("owner", ["p1", "p2", "p3", "p4"]);
const LINK = { id: "l1", org_id: "o1", discord_guild_id: "g1", discord_guild_name: "Store", status: "active",
  linked_by_user_id: "u1", linked_at: "2026-12-14T00:00:00Z", revoked_at: null };
const CATEGORY = { id: "c1", org_id: "o1", discord_guild_id: "g1", name: "Support", discord_category_channel_id: "9",
  staff_discord_role_ids: ["700"], is_active: true, version: 1 };

function newOrganization(asRole = OWNER) {
  vi.mocked(api.roles.listForMember).mockResolvedValue([asRole]);
  vi.mocked(api.roles.getPermissionMatrix).mockResolvedValue({ permissions: PERMS, roles: [OWNER] });
  vi.mocked(api.organizations.get).mockResolvedValue({ status: "active" } as never);
  vi.mocked(api.organizations.searchMembers).mockResolvedValue(page([], 1) as never);
  vi.mocked(api.discord.listGuildLinks).mockResolvedValue([]);
  vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([]);
  vi.mocked(api.ticketCategories.listPanels).mockResolvedValue([]);
  vi.mocked(api.tickets.search).mockResolvedValue(page([]) as never);
  vi.mocked(api.invitations.listPending).mockResolvedValue([]);
}

function fullySetUp() {
  newOrganization();
  vi.mocked(api.discord.listGuildLinks).mockResolvedValue([LINK]);
  vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([CATEGORY]);
  vi.mocked(api.tickets.search).mockResolvedValue(page([{ id: "t1", category_id: "c1" }]) as never);
  vi.mocked(api.organizations.searchMembers).mockResolvedValue(page([], 3) as never);
}

const renderIt = () => render(<MemoryRouter><GettingStarted orgId="o1" user={USER} /></MemoryRouter>);
/** The step whose own title (not a "First: …" note) matches. */
const stepItem = async (title: RegExp) => {
  await screen.findByRole("heading", { name: "Start here" });
  const items = [...document.querySelectorAll<HTMLLIElement>("li[data-state]")];
  const found = items.find((li) => title.test(li.querySelector("div > div")?.textContent ?? ""));
  if (!found) throw new Error(`no step ${title}`);
  return found;
};

beforeEach(() => {
  vi.clearAllMocks();
  newOrganization();
});

describe("GettingStarted", () => {
  it("guides a brand-new organization: one step done, Discord next, the rest waits", async () => {
    renderIt();
    expect(await screen.findByRole("heading", { name: "Start here" })).toBeInTheDocument();
    expect(screen.getByText(/1 \/ 5/)).toBeInTheDocument();
    expect((await stepItem(/Activate your account/)).dataset.state).toBe("done");
    const discord = await stepItem(/Connect your Discord server/);
    expect(within(discord).getByRole("link", { name: /Open Discord setup/ })).toHaveAttribute("href", "/discord");
    const panel = await stepItem(/Publish the ticket panel/);
    expect(panel.dataset.state).toBe("locked");
    expect(within(panel).queryByRole("link")).toBeNull();
    expect(within(panel).getByText(/First:/)).toBeInTheDocument();
    expect(within(await stepItem(/Invite your team/)).getByRole("link")).toHaveAttribute("href", "/invitations");
  });

  it("each step's action goes to its existing page", async () => {
    vi.mocked(api.discord.listGuildLinks).mockResolvedValue([LINK]);
    vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([{ ...CATEGORY, staff_discord_role_ids: [] }]);
    renderIt();
    const category = await stepItem(/Create a ticket category with a staff role/);
    expect(category.dataset.state).toBe("todo"); // a category without a staff role isn't enough
    expect(within(category).getByRole("link")).toHaveAttribute("href", "/discord");
  });

  it("folds into 'Setup complete' only when everything is done, and can be reopened", async () => {
    fullySetUp();
    renderIt();
    expect(await screen.findByText("Setup complete")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Start here" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show setup guide" }));
    expect(screen.getByText(/5 \/ 5/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Hide setup guide" }));
    expect(screen.getByText("Setup complete")).toBeInTheDocument();
  });

  it("can't be dismissed while setup is incomplete", async () => {
    renderIt();
    await screen.findByRole("heading", { name: "Start here" });
    expect(screen.queryByRole("button", { name: /Hide/ })).toBeNull();
  });

  it("is not shown to people without any setup permission", async () => {
    vi.mocked(api.roles.listForMember).mockResolvedValue([role("member", ["p4"])]);
    const { container } = renderIt();
    await vi.waitFor(() => expect(api.roles.getPermissionMatrix).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(container).toBeEmptyDOMElement();
    expect(api.discord.listGuildLinks).not.toHaveBeenCalled();
  });

  it("tells someone who can only invite to ask an owner for the Discord steps", async () => {
    vi.mocked(api.roles.listForMember).mockResolvedValue([role("inviter", ["p3"])]);
    vi.mocked(api.discord.listGuildLinks).mockRejectedValue(new Error("403"));
    renderIt();
    const discord = await stepItem(/Connect your Discord server/);
    expect(within(discord).getByText("Ask an owner or admin")).toBeInTheDocument();
    expect(within(discord).queryByRole("link")).toBeNull();
    expect(discord.dataset.state).toBe("unknown");
  });
});

describe("loadSetupFacts", () => {
  it("reads every fact from saved data", async () => {
    fullySetUp();
    expect(await loadSetupFacts("o1", USER)).toEqual({
      activated: true, discord: true, category: true, panel: true, team: true,
    });
  });

  it("ignores revoked links and tickets from outside the linked categories", async () => {
    vi.mocked(api.discord.listGuildLinks).mockResolvedValue([LINK, { ...LINK, id: "l2", discord_guild_id: "g2", status: "revoked" }]);
    vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([CATEGORY]);
    vi.mocked(api.tickets.search).mockResolvedValue(page([{ id: "t1", category_id: null }, { id: "t2", category_id: "other" }]) as never);
    const facts = await loadSetupFacts("o1", USER);
    expect(facts.panel).toBe(false);
    expect(api.ticketCategories.listForGuild).toHaveBeenCalledTimes(1);
    expect(api.ticketCategories.listForGuild).toHaveBeenCalledWith("o1", "g1", false);
  });

  it("a panel the bot recorded completes the step, before any ticket arrives", async () => {
    vi.mocked(api.discord.listGuildLinks).mockResolvedValue([LINK]);
    vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([CATEGORY]);
    vi.mocked(api.ticketCategories.listPanels).mockResolvedValue([
      { discord_guild_id: "g1", discord_channel_id: "5", discord_message_id: "77", posted_at: "2026-12-19T03:00:00Z" },
    ]);
    expect((await loadSetupFacts("o1", USER)).panel).toBe(true);
    vi.mocked(api.ticketCategories.listPanels).mockRejectedValue(new Error("down"));
    expect((await loadSetupFacts("o1", USER)).panel).toBeNull(); // can't tell: not "not done"
  });

  it("an inactive organization or unverified account is not activated", async () => {
    vi.mocked(api.organizations.get).mockResolvedValue({ status: "suspended" } as never);
    expect((await loadSetupFacts("o1", USER)).activated).toBe(false);
    vi.mocked(api.organizations.get).mockResolvedValue({ status: "active" } as never);
    expect((await loadSetupFacts("o1", { status: "pending_verification" })).activated).toBe(false);
  });

  it("a pending invitation counts as inviting the team; unreadable data stays unknown", async () => {
    vi.mocked(api.invitations.listPending).mockResolvedValue([{ id: "i1" }] as never);
    expect((await loadSetupFacts("o1", USER)).team).toBe(true);
    vi.mocked(api.invitations.listPending).mockRejectedValue(new Error("403"));
    expect((await loadSetupFacts("o1", USER)).team).toBeNull();
    vi.mocked(api.discord.listGuildLinks).mockRejectedValue(new Error("403"));
    expect((await loadSetupFacts("o1", USER))).toMatchObject({ discord: null, category: null, panel: null });
  });
});

describe("loadMyPermissions", () => {
  it("includes permissions inherited from parent roles", async () => {
    const parent = role("parent", ["p3"]);
    vi.mocked(api.roles.listForMember).mockResolvedValue([role("child", ["p4"], "parent")]);
    vi.mocked(api.roles.getPermissionMatrix).mockResolvedValue({ permissions: PERMS, roles: [parent] });
    expect([...(await loadMyPermissions("o1", "u1"))].sort()).toEqual(["organization:invite_member", "ticket:read"]);
  });

  it("is empty when the permission matrix can't be read", async () => {
    vi.mocked(api.roles.getPermissionMatrix).mockRejectedValue(new Error("403"));
    expect((await loadMyPermissions("o1", "u1")).size).toBe(0);
  });
});
