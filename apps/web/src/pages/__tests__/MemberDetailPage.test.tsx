import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "@guilddesk/api-client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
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
    organizations: { getMember: vi.fn(), suspendMember: vi.fn(), reactivateMember: vi.fn() },
    roles: { listForMember: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { MemberDetailPage } from "../MemberDetailPage";

beforeEach(() => {
  vi.mocked(api.organizations.getMember).mockReset();
  vi.mocked(api.roles.listForMember).mockReset();
  vi.mocked(api.organizations.suspendMember).mockReset();
  vi.mocked(api.organizations.reactivateMember).mockReset();
});

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/members/m1"]}>
      <Routes>
        <Route path="/members/:userId" element={<MemberDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("MemberDetailPage", () => {
  it("shows the member's profile and assigned roles", async () => {
    vi.mocked(api.organizations.getMember).mockResolvedValue({
      id: "m1", org_id: "org-1", email: "alice@example.com", display_name: "Alice", status: "active", mfa_enabled: true,
    });
    vi.mocked(api.roles.listForMember).mockResolvedValue([
      { id: "r1", org_id: null, name: "member", description: "", is_system_role: true, parent_role_id: null, permission_ids: [] },
    ]);

    renderPage();

    expect(await screen.findByText("Alice")).toBeInTheDocument();
    expect(screen.getByText("alice@example.com")).toBeInTheDocument();
    expect(screen.getByText("member")).toBeInTheDocument();
  });

  it("shows a no-roles message when the member has no roles assigned", async () => {
    vi.mocked(api.organizations.getMember).mockResolvedValue({
      id: "m1", org_id: "org-1", email: "alice@example.com", display_name: "Alice", status: "active", mfa_enabled: false,
    });
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);

    renderPage();

    expect(await screen.findByText(/no roles assigned/i)).toBeInTheDocument();
  });

  it("shows an error message when loading fails", async () => {
    vi.mocked(api.organizations.getMember).mockRejectedValue(new Error("boom"));
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);

    renderPage();

    expect(await screen.findByText("Failed to load this member.")).toBeInTheDocument();
  });

  const ALICE = { id: "m1", org_id: "org-1", email: "alice@example.com", display_name: "Alice", status: "active", mfa_enabled: false };

  it("suspends a member with a recorded reason", async () => {
    const user = userEvent.setup();
    vi.mocked(api.organizations.getMember).mockResolvedValue(ALICE);
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);
    vi.mocked(api.organizations.suspendMember).mockResolvedValue({ ...ALICE, status: "suspended" });
    const prompt = vi.spyOn(window, "prompt").mockReturnValue("Spamming tickets");

    renderPage();
    await user.click(await screen.findByRole("button", { name: "Suspend member" }));

    expect(api.organizations.suspendMember).toHaveBeenCalledWith("m1", "Spamming tickets");
    expect(await screen.findByRole("button", { name: "Reactivate member" })).toBeInTheDocument();
    prompt.mockRestore();
  });

  it("does nothing when no reason is given", async () => {
    const user = userEvent.setup();
    vi.mocked(api.organizations.getMember).mockResolvedValue(ALICE);
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);
    const prompt = vi.spyOn(window, "prompt").mockReturnValue("  ");

    renderPage();
    await user.click(await screen.findByRole("button", { name: "Suspend member" }));

    expect(api.organizations.suspendMember).not.toHaveBeenCalled();
    prompt.mockRestore();
  });

  it("never offers to suspend yourself", async () => {
    vi.mocked(api.organizations.getMember).mockResolvedValue({ ...ALICE, id: "u1" });
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);

    renderPage();
    await screen.findByText("Alice");

    expect(screen.queryByRole("button", { name: "Suspend member" })).toBeNull();
  });

  it("shows the API's refusal, e.g. for the organization owner", async () => {
    const user = userEvent.setup();
    vi.mocked(api.organizations.getMember).mockResolvedValue(ALICE);
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);
    vi.mocked(api.organizations.suspendMember).mockImplementation(() =>
      Promise.reject(new ApiRequestError(409, { code: "CONFLICT", message: "The organization owner cannot be suspended", correlation_id: null, details: [] })),
    );
    const prompt = vi.spyOn(window, "prompt").mockReturnValue("reason");

    renderPage();
    await user.click(await screen.findByRole("button", { name: "Suspend member" }));

    expect(await screen.findByText("The organization owner cannot be suspended")).toBeInTheDocument();
    prompt.mockRestore();
  });

  it("reactivates a suspended member after confirmation", async () => {
    const user = userEvent.setup();
    vi.mocked(api.organizations.getMember).mockResolvedValue({ ...ALICE, status: "suspended" });
    vi.mocked(api.roles.listForMember).mockResolvedValue([]);
    vi.mocked(api.organizations.reactivateMember).mockResolvedValue(ALICE);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    renderPage();
    await user.click(await screen.findByRole("button", { name: "Reactivate member" }));

    expect(api.organizations.reactivateMember).toHaveBeenCalledWith("m1");
    confirm.mockRestore();
  });
});
