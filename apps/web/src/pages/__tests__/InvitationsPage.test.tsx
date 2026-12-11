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
    invitations: { listPending: vi.fn(), create: vi.fn(), revoke: vi.fn() },
    roles: { listForOrg: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { InvitationsPage } from "../InvitationsPage";

const SAMPLE_INVITATION = {
  id: "i1", org_id: "org-1", email: "new.hire@example.com", role_id: "r1", invited_by_user_id: "u1",
  status: "pending", created_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-08T00:00:00Z",
};

const SAMPLE_ROLES = [
  { id: "r1", org_id: "org-1", name: "Support", description: "", is_system_role: false, parent_role_id: null, permission_ids: [] },
];

beforeEach(() => {
  vi.mocked(api.invitations.listPending).mockReset();
  vi.mocked(api.invitations.create).mockReset();
  vi.mocked(api.invitations.revoke).mockReset();
  vi.mocked(api.roles.listForOrg).mockReset();
  vi.mocked(api.roles.listForOrg).mockResolvedValue(SAMPLE_ROLES);
});

describe("InvitationsPage", () => {
  it("renders pending invitations with their role name resolved", async () => {
    vi.mocked(api.invitations.listPending).mockResolvedValue([SAMPLE_INVITATION]);

    render(<InvitationsPage />);

    const table = await screen.findByRole("table");
    expect(within(table).getByText("new.hire@example.com")).toBeInTheDocument();
    expect(within(table).getByText("Support")).toBeInTheDocument();
  });

  it("shows an empty state when there are no pending invitations", async () => {
    vi.mocked(api.invitations.listPending).mockResolvedValue([]);

    render(<InvitationsPage />);

    expect(await screen.findByText("No pending invitations.")).toBeInTheDocument();
  });

  it("shows an error state with retry when loading invitations fails", async () => {
    vi.mocked(api.invitations.listPending).mockRejectedValueOnce(new Error("boom"));
    vi.mocked(api.invitations.listPending).mockResolvedValueOnce([SAMPLE_INVITATION]);

    render(<InvitationsPage />);

    expect(await screen.findByText("Failed to load invitations.")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByText("new.hire@example.com")).toBeInTheDocument();
  });

  it("creates a new invitation and reloads the list", async () => {
    const user = userEvent.setup();
    vi.mocked(api.invitations.listPending).mockResolvedValueOnce([]).mockResolvedValueOnce([SAMPLE_INVITATION]);
    vi.mocked(api.invitations.create).mockResolvedValue(SAMPLE_INVITATION);

    render(<InvitationsPage />);
    await screen.findByText("No pending invitations.");

    await user.type(screen.getByLabelText("Email to invite"), "new.hire@example.com");
    await user.selectOptions(screen.getByLabelText("Role for invitation"), "r1");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));

    await waitFor(() => {
      expect(api.invitations.create).toHaveBeenCalledWith("org-1", "new.hire@example.com", "r1");
    });
    expect(await screen.findByText("new.hire@example.com")).toBeInTheDocument();
  });

  it("shows an error when creating an invitation fails", async () => {
    const user = userEvent.setup();
    vi.mocked(api.invitations.listPending).mockResolvedValue([]);
    vi.mocked(api.invitations.create).mockRejectedValue(new Error("boom"));

    render(<InvitationsPage />);
    await screen.findByText("No pending invitations.");

    await user.type(screen.getByLabelText("Email to invite"), "new.hire@example.com");
    await user.selectOptions(screen.getByLabelText("Role for invitation"), "r1");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));

    expect(await screen.findByText("Couldn't send that invitation.")).toBeInTheDocument();
  });

  describe("invitation role default (security: never preselect org_owner)", () => {
    const OWNER = { id: "r-owner", org_id: null, name: "org_owner", description: "", is_system_role: true, parent_role_id: null, permission_ids: ["p1", "p2"] };
    const ADMIN = { id: "r-admin", org_id: null, name: "org_admin", description: "", is_system_role: true, parent_role_id: null, permission_ids: ["p1"] };
    const MEMBER = { id: "r-member", org_id: null, name: "member", description: "", is_system_role: true, parent_role_id: null, permission_ids: [] };

    it("preselects the member role even when org_owner is listed first", async () => {
      const user = userEvent.setup();
      vi.mocked(api.roles.listForOrg).mockResolvedValue([OWNER, ADMIN, MEMBER]);
      vi.mocked(api.invitations.listPending).mockResolvedValue([]);
      vi.mocked(api.invitations.create).mockResolvedValue(SAMPLE_INVITATION);

      render(<InvitationsPage />);
      await screen.findByText("No pending invitations.");

      const select = screen.getByLabelText("Role for invitation");
      await waitFor(() => expect(select).toHaveValue("r-member"));

      await user.type(screen.getByLabelText("Email to invite"), "new.hire@example.com");
      await user.click(screen.getByRole("button", { name: "Send invitation" }));
      await waitFor(() => {
        expect(api.invitations.create).toHaveBeenCalledWith("org-1", "new.hire@example.com", "r-member");
      });
    });

    it("sends the role the inviter explicitly selects", async () => {
      const user = userEvent.setup();
      vi.mocked(api.roles.listForOrg).mockResolvedValue([OWNER, ADMIN, MEMBER]);
      vi.mocked(api.invitations.listPending).mockResolvedValue([]);
      vi.mocked(api.invitations.create).mockResolvedValue(SAMPLE_INVITATION);

      render(<InvitationsPage />);
      await screen.findByText("No pending invitations.");
      await waitFor(() => expect(screen.getByLabelText("Role for invitation")).toHaveValue("r-member"));

      await user.type(screen.getByLabelText("Email to invite"), "new.admin@example.com");
      await user.selectOptions(screen.getByLabelText("Role for invitation"), "r-admin");
      await user.click(screen.getByRole("button", { name: "Send invitation" }));

      await waitFor(() => {
        expect(api.invitations.create).toHaveBeenCalledWith("org-1", "new.admin@example.com", "r-admin");
      });
    });

    it("preselects nothing without a member role, so sending requires an explicit choice", async () => {
      const user = userEvent.setup();
      vi.mocked(api.roles.listForOrg).mockResolvedValue([OWNER, ADMIN]);
      vi.mocked(api.invitations.listPending).mockResolvedValue([]);

      render(<InvitationsPage />);
      await screen.findByText("No pending invitations.");
      await screen.findByRole("option", { name: "org_owner" });

      expect(screen.getByLabelText("Role for invitation")).toHaveValue("");
      await user.type(screen.getByLabelText("Email to invite"), "new.hire@example.com");
      expect(screen.getByRole("button", { name: "Send invitation" })).toBeDisabled();
      expect(api.invitations.create).not.toHaveBeenCalled();
    });
  });

  it("revokes an invitation after confirmation", async () => {
    const user = userEvent.setup();
    vi.mocked(api.invitations.listPending).mockResolvedValue([SAMPLE_INVITATION]);
    vi.mocked(api.invitations.revoke).mockResolvedValue(undefined);
    vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<InvitationsPage />);
    await screen.findByText("new.hire@example.com");

    await user.click(screen.getByRole("button", { name: "Revoke" }));

    await waitFor(() => {
      expect(api.invitations.revoke).toHaveBeenCalledWith("org-1", "i1");
    });
    expect(screen.queryByText("new.hire@example.com")).not.toBeInTheDocument();
  });

  it("does not revoke when the confirmation is declined", async () => {
    const user = userEvent.setup();
    vi.mocked(api.invitations.listPending).mockResolvedValue([SAMPLE_INVITATION]);
    vi.spyOn(window, "confirm").mockReturnValue(false);

    render(<InvitationsPage />);
    await screen.findByText("new.hire@example.com");

    await user.click(screen.getByRole("button", { name: "Revoke" }));

    expect(api.invitations.revoke).not.toHaveBeenCalled();
  });
});
