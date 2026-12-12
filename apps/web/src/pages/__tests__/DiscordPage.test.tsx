import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({
    status: "authenticated",
    user: { id: "u1", org_id: "org-1", email: "a@b.com", display_name: "A", status: "active", mfa_enabled: false },
  }),
}));

vi.mock("../../api/apiClient", () => ({
  api: {
    discord: { createSetupCode: vi.fn(), listGuildLinks: vi.fn(), unlink: vi.fn() },
    ticketCategories: { listForGuild: vi.fn(), update: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { DiscordPage } from "../DiscordPage";

const LINK = { id: "l1", org_id: "org-1", discord_guild_id: "g1", discord_guild_name: "Test Server", status: "active",
  linked_by_user_id: "u1", linked_at: "2026-12-12T10:00:00Z", revoked_at: null };
const REVOKED = { ...LINK, id: "l2", discord_guild_name: "Old Server", status: "revoked", revoked_at: "2026-12-11T00:00:00Z" };
const BILLING = { id: "c1", org_id: "org-1", discord_guild_id: "g1", name: "Billing", discord_category_channel_id: "9",
  staff_discord_role_ids: [], is_active: true, version: 1 };

beforeEach(() => {
  vi.mocked(api.discord.listGuildLinks).mockReset().mockResolvedValue([LINK, REVOKED]);
  vi.mocked(api.discord.createSetupCode).mockReset();
  vi.mocked(api.discord.unlink).mockReset().mockResolvedValue(undefined);
  vi.mocked(api.ticketCategories.listForGuild).mockReset().mockResolvedValue([BILLING]);
  vi.mocked(api.ticketCategories.update).mockReset();
});

const renderPage = () => render(<MemoryRouter><DiscordPage /></MemoryRouter>);

describe("DiscordPage", () => {
  it("lists only active links, each with its ticket categories", async () => {
    renderPage();

    expect(await screen.findByText("Test Server")).toBeInTheDocument();
    expect(screen.queryByText("Old Server")).toBeNull();
    expect(await screen.findByText("Billing")).toBeInTheDocument();
    expect(api.ticketCategories.listForGuild).toHaveBeenCalledWith("org-1", "g1");
  });

  it("creates a one-time setup code and shows it with its expiry", async () => {
    vi.mocked(api.discord.createSetupCode).mockResolvedValue({
      raw_code: "ABCD-1234", invite_url: "https://discord.com/oauth2/authorize?x", expires_at: "2026-12-12T10:15:00Z",
    });
    renderPage();

    await userEvent.setup().click(screen.getByRole("button", { name: "Create setup code" }));

    expect(await screen.findByText("ABCD-1234")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add the GuildDesk bot to a server" })).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("explains a missing permission instead of a raw error", async () => {
    vi.mocked(api.discord.listGuildLinks).mockRejectedValue(
      new ApiRequestError(403, { code: "FORBIDDEN", message: "Forbidden", correlation_id: null, details: [] }),
    );
    renderPage();

    expect(await screen.findByText("You don't have permission to manage the Discord integration.")).toBeInTheDocument();
  });

  it("unlinks a server only after confirmation", async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    renderPage();
    const button = await screen.findByRole("button", { name: "Unlink" });

    await user.click(button);
    expect(api.discord.unlink).not.toHaveBeenCalled();
    await user.click(button);
    expect(api.discord.unlink).toHaveBeenCalledWith("org-1", "l1");
    confirm.mockRestore();
  });

  it("renames and deactivates a category, confirming the deactivation", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(api.ticketCategories.update)
      .mockResolvedValueOnce({ ...BILLING, name: "Payments", version: 2 })
      .mockResolvedValueOnce({ ...BILLING, name: "Payments", is_active: false, version: 3 });
    renderPage();
    const list = await screen.findByRole("list", { name: "Ticket categories in Test Server" });

    await user.click(within(list).getByRole("button", { name: "Rename" }));
    const input = within(list).getByRole("textbox", { name: "New name for Billing" });
    await user.clear(input);
    await user.type(input, "Payments");
    await user.click(within(list).getByRole("button", { name: "Save" }));
    expect(api.ticketCategories.update).toHaveBeenCalledWith("org-1", "c1", { name: "Payments", expected_version: 1 });
    expect(await within(list).findByText("Payments")).toBeInTheDocument();

    await user.click(within(list).getByRole("button", { name: "Deactivate" }));
    expect(api.ticketCategories.update).toHaveBeenLastCalledWith("org-1", "c1", { is_active: false, expected_version: 2 });
    expect(await within(list).findByText(/Payments \(inactive\)/)).toBeInTheDocument();
  });

  it("explains a concurrent edit", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(api.ticketCategories.update).mockRejectedValue(
      new ApiRequestError(409, { code: "CONFLICT", message: "Conflict", correlation_id: null, details: [] }),
    );
    renderPage();
    const list = await screen.findByRole("list", { name: "Ticket categories in Test Server" });

    await userEvent.setup().click(within(list).getByRole("button", { name: "Deactivate" }));

    expect(await screen.findByText(/Someone else changed this category/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
  });
});
