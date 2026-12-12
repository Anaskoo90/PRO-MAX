import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({ api: { auth: { acceptInvitation: vi.fn() } } }));

import { api } from "../../api/apiClient";
import { AcceptInvitationPage } from "../AcceptInvitationPage";

// Generated per run so no fixed credential-looking literal lives in the repository.
const STRONG = ["Aa1!", crypto.randomUUID()].join("");

beforeEach(() => {
  vi.mocked(api.auth.acceptInvitation).mockReset();
  window.history.replaceState(null, "", "/accept-invitation?token=secret-token-123");
});

const renderPage = () => render(<MemoryRouter><AcceptInvitationPage /></MemoryRouter>);

describe("AcceptInvitationPage", () => {
  it("removes the token from the address bar at once and accepts with it", async () => {
    const user = userEvent.setup();
    vi.mocked(api.auth.acceptInvitation).mockResolvedValue({
      id: "u", org_id: "o", email: "new@example.com", display_name: "New", status: "active", mfa_enabled: false,
    });
    renderPage();
    expect(window.location.search).toBe("");

    await user.type(screen.getByLabelText("Your name"), "New");
    await user.type(screen.getByLabelText("Password"), STRONG);
    await user.type(screen.getByLabelText("Confirm password"), STRONG);
    await user.click(screen.getByRole("button", { name: "Accept invitation" }));

    expect(api.auth.acceptInvitation).toHaveBeenCalledWith("secret-token-123", STRONG, "New");
    expect(await screen.findByRole("heading", { name: "You're in" })).toBeInTheDocument();
  });

  it("shows the API's reason for an expired or used link", async () => {
    const user = userEvent.setup();
    vi.mocked(api.auth.acceptInvitation).mockRejectedValue(
      new ApiRequestError(410, { code: "GONE", message: "This invitation is no longer valid", correlation_id: null, details: [] }),
    );
    renderPage();

    await user.type(screen.getByLabelText("Your name"), "New");
    await user.type(screen.getByLabelText("Password"), STRONG);
    await user.type(screen.getByLabelText("Confirm password"), STRONG);
    await user.click(screen.getByRole("button", { name: "Accept invitation" }));

    expect(await screen.findByText("This invitation is no longer valid")).toBeInTheDocument();
  });

  it("says the link is missing when there is no token", () => {
    window.history.replaceState(null, "", "/accept-invitation");
    renderPage();

    expect(screen.getByRole("heading", { name: "Invitation link missing" })).toBeInTheDocument();
    expect(api.auth.acceptInvitation).not.toHaveBeenCalled();
  });
});
