import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@guilddesk/api-client";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({ user: { id: "u1", org_id: "org-1", email: "a@b.com", display_name: "A", status: "active" } }),
}));
vi.mock("../../work/workUtils", async (orig) => ({
  ...(await orig<object>()),
  useOrgMembers: () => [{ id: "u1", display_name: "Mona", email: "m@b.com" }],
}));
vi.mock("../../api/apiClient", () => ({
  api: { work: { monthlyReport: vi.fn() }, ticketDetail: { discordNames: vi.fn().mockResolvedValue({ "9": "Sara" }) } },
}));

import { api } from "../../api/apiClient";
import { ReportsPage } from "../ReportsPage";

const page = () => render(<MemoryRouter><ReportsPage /></MemoryRouter>);

describe("ReportsPage", () => {
  it("shows tickets, the team, money net of refunds and commissions owed", async () => {
    vi.mocked(api.work.monthlyReport).mockResolvedValue({
      month: "2026-12", tickets: { opened: 4, closed: 2, open_now: 2 },
      staff: [{ discord_user_id: "9", user_id: null, closed: 2, resolved: 1, open_now: 1, avg_hours_to_close: 3.5 }],
      revenue: [{ currency: "EGP", payments: 4, received: "200.00", refunds: 1, refunded: "30.00", net: "170.00" }],
      commissions: [{ user_id: "u1", totals: { EGP: "17.00" }, approved: false }],
    });
    page();
    expect(await screen.findByText("Sara")).toBeInTheDocument();
    const revenue = screen.getByRole("table", { name: "Revenue" });
    expect(within(revenue).getByText("200.00 EGP (4)")).toBeInTheDocument();
    expect(within(revenue).getByText("30.00 EGP (1)")).toBeInTheDocument();
    expect(within(revenue).getByText("170.00 EGP")).toBeInTheDocument();
    expect(screen.getByText("17.00 EGP")).toBeInTheDocument();
    expect(screen.getByText("Not approved yet")).toBeInTheDocument();
  });

  it("tells members the reports are for owners and admins", async () => {
    vi.mocked(api.work.monthlyReport).mockRejectedValue(
      new ApiRequestError(403, { code: "FORBIDDEN", message: "Missing permission 'organization:update'", details: [] } as never));
    page();
    expect(await screen.findByText("Only owners and admins can see reports.")).toBeInTheDocument();
  });
});
