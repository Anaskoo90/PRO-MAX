import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    discord: { listGuildLinks: vi.fn() },
    ticketCategories: { listForGuild: vi.fn() },
    tickets: { search: vi.fn() },
    organizations: { searchMembers: vi.fn() },
    invitations: { listPending: vi.fn() },
    work: { listShifts: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { GettingStarted, loadSetupProgress } from "../GettingStarted";

const page = (total: number) => ({ data: [], page: 1, page_size: 1, total, total_pages: total });
const LINK = { id: "l1", org_id: "o1", discord_guild_id: "g1", discord_guild_name: "Store", status: "active",
  linked_by_user_id: "u1", linked_at: "2026-12-14T00:00:00Z", revoked_at: null };

function freshStore() {
  vi.mocked(api.discord.listGuildLinks).mockResolvedValue([]);
  vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([]);
  vi.mocked(api.tickets.search).mockResolvedValue(page(0));
  vi.mocked(api.organizations.searchMembers).mockResolvedValue(page(1));
  vi.mocked(api.invitations.listPending).mockResolvedValue([]);
  vi.mocked(api.work.listShifts).mockResolvedValue([]);
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  freshStore();
});

describe("GettingStarted", () => {
  it("shows all five steps to a brand-new store, each with a way to do it", async () => {
    render(<MemoryRouter><GettingStarted orgId="o1" /></MemoryRouter>);
    expect(await screen.findByRole("heading", { name: "Start here" })).toBeInTheDocument();
    expect(screen.getByText(/0 \/ 5/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open Discord setup/ })).toHaveAttribute("href", "/discord");
    expect(screen.getByRole("link", { name: /Invite people/ })).toHaveAttribute("href", "/invitations");
    expect(screen.getByText("/ticket-panel-post")).toBeInTheDocument();
  });

  it("ticks steps off from the real data", async () => {
    vi.mocked(api.discord.listGuildLinks).mockResolvedValue([LINK, { ...LINK, id: "l2", status: "revoked" }]);
    vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([{ id: "c1" }] as never);
    vi.mocked(api.tickets.search).mockResolvedValue(page(3));
    vi.mocked(api.invitations.listPending).mockResolvedValue([{ id: "i1" }] as never);

    const progress = await loadSetupProgress("o1");

    expect(progress).toEqual({
      discordLinked: true, categoryCreated: true, firstTicket: true, teamInvited: true, shiftsAdded: false,
    });
    expect(api.ticketCategories.listForGuild).toHaveBeenCalledTimes(1); // only the active link
  });

  it("counts an unreadable step as not done instead of failing", async () => {
    vi.mocked(api.discord.listGuildLinks).mockRejectedValue(new Error("403"));
    expect((await loadSetupProgress("o1")).discordLinked).toBe(false);
  });

  it("disappears once everything is set up", async () => {
    vi.mocked(api.discord.listGuildLinks).mockResolvedValue([LINK]);
    vi.mocked(api.ticketCategories.listForGuild).mockResolvedValue([{ id: "c1" }] as never);
    vi.mocked(api.tickets.search).mockResolvedValue(page(1));
    vi.mocked(api.organizations.searchMembers).mockResolvedValue(page(4));
    vi.mocked(api.work.listShifts).mockResolvedValue([{ id: "s1" }] as never);
    const { container } = render(<MemoryRouter><GettingStarted orgId="o1" /></MemoryRouter>);
    await vi.waitFor(() => expect(api.work.listShifts).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(container).toBeEmptyDOMElement();
  });

  it("can be hidden, and stays hidden for that organization", async () => {
    const first = render(<MemoryRouter><GettingStarted orgId="o1" /></MemoryRouter>);
    await userEvent.click(await screen.findByRole("button", { name: "Hide this list" }));
    expect(screen.queryByRole("heading", { name: "Start here" })).toBeNull();
    first.unmount();
    const { container } = render(<MemoryRouter><GettingStarted orgId="o1" /></MemoryRouter>);
    expect(container).toBeEmptyDOMElement();
  });
});
