import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({ user: { id: "u1", org_id: "o1", email: "a@b.com", display_name: "Mo", status: "active" } }),
}));
vi.mock("../../api/apiClient", () => ({
  api: {
    discord: { listMemberLinks: vi.fn(), requestMemberLinkCode: vi.fn(), unlinkMember: vi.fn() },
    ticketDetail: { discordNames: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { DiscordAccountSection } from "../DiscordAccountSection";

const LINK = { user_id: "u1", discord_user_id: "900", linked_at: "2026-12-18T10:00:00Z" };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.ticketDetail.discordNames).mockResolvedValue({ "900": "mo_store" });
});

describe("DiscordAccountSection", () => {
  it("gives an unlinked member a code and the exact command to type", async () => {
    vi.mocked(api.discord.listMemberLinks).mockResolvedValue([{ ...LINK, user_id: "someone-else" }]);
    vi.mocked(api.discord.requestMemberLinkCode).mockResolvedValue({
      code: "ABCD2345", expires_at: "2026-12-18T10:10:00Z", command: "/link-account code:ABCD2345",
    });
    render(<DiscordAccountSection />);
    expect(await screen.findByText("Not linked yet.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Link Discord account" }));
    expect(api.discord.requestMemberLinkCode).toHaveBeenCalledWith("o1");
    expect(await screen.findByLabelText("Command to type in Discord")).toHaveTextContent("/link-account code:ABCD2345");
  });

  it("shows who you're linked to and lets you unlink", async () => {
    vi.mocked(api.discord.listMemberLinks).mockResolvedValueOnce([LINK]).mockResolvedValueOnce([]);
    vi.mocked(api.discord.unlinkMember).mockResolvedValue();
    render(<DiscordAccountSection />);
    expect(await screen.findByText("mo_store")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Unlink Discord account" }));
    expect(api.discord.unlinkMember).toHaveBeenCalledWith("o1", "u1");
    expect(await screen.findByText("Not linked yet.")).toBeInTheDocument();
  });

  it("'check again' picks up a link made in Discord", async () => {
    vi.mocked(api.discord.listMemberLinks).mockResolvedValueOnce([]).mockResolvedValueOnce([LINK]);
    vi.mocked(api.discord.requestMemberLinkCode).mockResolvedValue({
      code: "ABCD2345", expires_at: "2026-12-18T10:10:00Z", command: "/link-account code:ABCD2345",
    });
    render(<DiscordAccountSection />);
    await userEvent.click(await screen.findByRole("button", { name: "Link Discord account" }));
    await userEvent.click(await screen.findByRole("button", { name: "I've done it, check again" }));
    expect(await screen.findByText("mo_store")).toBeInTheDocument();
  });
});
