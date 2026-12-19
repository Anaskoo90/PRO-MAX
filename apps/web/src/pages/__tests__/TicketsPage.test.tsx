import { MemoryRouter } from "react-router-dom";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({
    status: "authenticated",
    user: { id: "u1", org_id: "org-1", email: "a@b.com", display_name: "A", status: "active", mfa_enabled: false },
    login: vi.fn(),
    completeMfaChallenge: vi.fn(),
    logout: vi.fn(),
  }),
}));

vi.mock("../../api/apiClient", () => ({
  api: {
    tickets: { search: vi.fn() },
    ticketDetail: { discordNames: vi.fn().mockResolvedValue({}) },
    discord: { listMemberLinks: vi.fn().mockResolvedValue([]) },
    organizations: { searchMembers: vi.fn().mockResolvedValue({ data: [], total: 0, page: 1, page_size: 100, total_pages: 1 }) },
  },
}));

import { api } from "../../api/apiClient";
import { TicketsPage } from "../TicketsPage";

const SAMPLE_TICKET = {
  id: "t1",
  ticket_number: 1,
  title: "Need help",
  status: "open",
  discord_channel_id: "c1",
  opener_discord_user_id: "1",
  claimed_by_discord_user_id: null,
  created_at: "2026-01-01T00:00:00Z",
  closed_at: null,
};

beforeEach(() => {
  vi.mocked(api.tickets.search).mockReset();
});

describe("TicketsPage", () => {
  it("renders tickets returned from the search API", async () => {
    vi.mocked(api.tickets.search).mockResolvedValue({
      data: [SAMPLE_TICKET],
      page: 1,
      page_size: 20,
      total: 1,
      total_pages: 1,
    });

    render(
      <MemoryRouter>
        <TicketsPage />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Need help")).toBeInTheDocument();
    expect(api.tickets.search).toHaveBeenCalledWith("org-1", {
      page: 1,
      page_size: 20,
      status: undefined,
      sort: "-created_at",
    });
  });

  it("shows an empty state when there are no matching tickets", async () => {
    vi.mocked(api.tickets.search).mockResolvedValue({ data: [], page: 1, page_size: 20, total: 0, total_pages: 0 });

    render(
      <MemoryRouter>
        <TicketsPage />
      </MemoryRouter>,
    );

    expect(await screen.findByText(/no tickets match/i)).toBeInTheDocument();
  });

  it("re-fetches with the new status filter and resets back to page 1", async () => {
    const user = userEvent.setup();
    vi.mocked(api.tickets.search).mockResolvedValue({
      data: [SAMPLE_TICKET],
      page: 1,
      page_size: 20,
      total: 1,
      total_pages: 1,
    });

    render(
      <MemoryRouter>
        <TicketsPage />
      </MemoryRouter>,
    );
    await screen.findByText("Need help");

    await user.selectOptions(screen.getByLabelText(/status/i), "open");

    await waitFor(() => {
      expect(api.tickets.search).toHaveBeenLastCalledWith("org-1", {
        page: 1,
        page_size: 20,
        status: "open",
        sort: "-created_at",
      });
    });
  });

  it("filters by priority and by tickets escalated to me, and shows each ticket's priority", async () => {
    const user = userEvent.setup();
    vi.mocked(api.tickets.search).mockResolvedValue({
      data: [{ ...SAMPLE_TICKET, priority: "urgent", escalated_to_user_id: "u1" }],
      page: 1, page_size: 20, total: 1, total_pages: 1,
    });
    render(
      <MemoryRouter>
        <TicketsPage />
      </MemoryRouter>,
    );
    await screen.findByText("Need help");
    const row = screen.getByRole("row", { name: /Need help/ });
    expect(within(row).getByText("Urgent")).toBeInTheDocument();
    expect(within(row).getByLabelText("Escalated")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Priority"), "urgent");
    await user.click(screen.getByLabelText("Escalated to me"));
    await user.selectOptions(screen.getByLabelText(/sort by/i), "-priority,-created_at");
    await waitFor(() => {
      expect(api.tickets.search).toHaveBeenLastCalledWith("org-1", expect.objectContaining({
        page: 1, priority: "urgent", escalated_to_me: true, sort: "-priority,-created_at",
      }));
    });
  });

  it("disables Previous on the first page and fetches page 2 on Next", async () => {
    const user = userEvent.setup();
    vi.mocked(api.tickets.search).mockResolvedValue({
      data: [SAMPLE_TICKET],
      page: 1,
      page_size: 20,
      total: 40,
      total_pages: 2,
    });

    render(
      <MemoryRouter>
        <TicketsPage />
      </MemoryRouter>,
    );
    await screen.findByText("Need help");

    expect(screen.getByRole("button", { name: /previous/i })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: /next/i }));

    await waitFor(() => {
      expect(api.tickets.search).toHaveBeenLastCalledWith("org-1", {
        page: 2,
        page_size: 20,
        status: undefined,
        sort: "-created_at",
      });
    });
  });

  it("links each ticket to its conversation page", async () => {
    vi.mocked(api.tickets.search).mockResolvedValue({ data: [SAMPLE_TICKET], page: 1, page_size: 20, total: 1, total_pages: 1 });

    render(
      <MemoryRouter>
        <TicketsPage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("link", { name: SAMPLE_TICKET.title })).toHaveAttribute("href", `/tickets/${SAMPLE_TICKET.id}`);
  });
  it("shows who claimed a ticket by Discord name, falling back to the ID", async () => {
    vi.mocked(api.ticketDetail.discordNames).mockResolvedValue({ "777": "Mo Mate" });
    vi.mocked(api.tickets.search).mockResolvedValue({
      data: [
        { ...SAMPLE_TICKET, claimed_by_discord_user_id: "777" },
        { ...SAMPLE_TICKET, id: "t2", ticket_number: 2, claimed_by_discord_user_id: "888" },
      ],
      page: 1, page_size: 20, total: 2, total_pages: 1,
    });
    render(<MemoryRouter><TicketsPage /></MemoryRouter>);
    expect(await screen.findByText("Mo Mate")).toBeInTheDocument();
    expect(screen.getByText("888")).toBeInTheDocument();
    expect(api.ticketDetail.discordNames).toHaveBeenCalledWith("org-1", ["777", "888"]);
  });
});
