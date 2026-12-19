import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({ user: { email: "a@b.com" }, logout: vi.fn() }),
}));
vi.mock("../../api/apiClient", () => ({
  api: { work: { unreadNotificationCount: vi.fn().mockResolvedValue({ count: 2 }) } },
}));

import { AppShell } from "../AppShell";

const renderShell = () => render(<MemoryRouter initialEntries={["/tickets"]}><AppShell /></MemoryRouter>);

describe("AppShell sidebar", () => {
  it("groups the existing pages under Support, Team, Work and Settings", () => {
    renderShell();
    const group = (name: string) => screen.getByRole("group", { name });
    const links = (name: string) => within(group(name)).getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(links("Support")).toEqual(["/tickets", "/orders", "/customers"]);
    expect(links("Team")).toEqual(["/members", "/invitations", "/roles", "/schedule", "/commissions", "/reports"]);
    expect(links("Work")).toEqual(["/work"]);
    expect(links("Settings")).toEqual(["/discord", "/settings", "/audit-log"]);
  });

  it("keeps every route exactly once, with home and the inbox first", () => {
    renderShell();
    const hrefs = within(screen.getByRole("navigation")).getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(hrefs.slice(0, 2)).toEqual(["/", "/notifications"]);
    expect([...hrefs].sort()).toEqual([
      "/", "/audit-log", "/commissions", "/customers", "/discord", "/invitations", "/members", "/notifications",
      "/orders", "/reports", "/roles", "/schedule", "/settings", "/tickets", "/work",
    ]);
  });

  it("still marks the current page and shows unread notifications", async () => {
    renderShell();
    expect(screen.getByRole("link", { name: "Tickets" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByLabelText("2 unread")).toBeInTheDocument();
  });
});
