import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "@guilddesk/api-client";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    auth: {
      getMyProfile: vi.fn(),
      changeUsername: vi.fn(),
      requestEmailChange: vi.fn(),
      confirmEmailChange: vi.fn(),
      changePassword: vi.fn(),
    },
  },
}));

// The Discord account section has its own tests (DiscordAccountSection.test.tsx).
vi.mock("../DiscordAccountSection", () => ({ DiscordAccountSection: () => null }));

import { api } from "../../api/apiClient";
import { AccountSettings } from "../AccountSettings";
import { takeEmailChangeTokenFromUrl } from "../accountSettingsHelpers";

const PROFILE = {
  id: "u1", org_id: "o1", email: "me@example.com", display_name: "Me", status: "active",
  mfa_enabled: false, username: null as string | null,
};

function apiError(status: number, message: string, details: { field: string; message: string }[] = []) {
  return new ApiRequestError(status, { code: status === 409 ? "CONFLICT" : "VALIDATION_FAILED", message, correlation_id: null, details });
}

beforeEach(() => {
  for (const fn of Object.values(api.auth)) vi.mocked(fn).mockReset();
  vi.mocked(api.auth.getMyProfile).mockResolvedValue({ ...PROFILE });
});

describe("AccountSettings: username", () => {
  it("saves the username and confirms it", async () => {
    vi.mocked(api.auth.changeUsername).mockResolvedValue({ ...PROFILE, username: "anas.k" });
    render(<AccountSettings />);
    const input = await screen.findByRole("textbox", { name: "Username" });
    await userEvent.type(input, "  Anas.K ");
    await userEvent.click(screen.getByRole("button", { name: "Save username" }));

    expect(api.auth.changeUsername).toHaveBeenCalledWith("Anas.K");
    expect(await screen.findByText("Your username is now anas.k.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Username" })).toHaveValue("anas.k");
  });

  it("shows the server's message when the username is taken", async () => {
    vi.mocked(api.auth.changeUsername).mockRejectedValue(apiError(409, "This username is already taken in your organization"));
    render(<AccountSettings />);
    await userEvent.type(await screen.findByRole("textbox", { name: "Username" }), "taken");
    await userEvent.click(screen.getByRole("button", { name: "Save username" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This username is already taken in your organization");
    expect(screen.queryByText(/Your username is now/)).not.toBeInTheDocument();
  });

  it("explains a request that never reached the API instead of failing silently", async () => {
    vi.mocked(api.auth.changeUsername).mockRejectedValue(
      new ApiRequestError(0, { code: "NETWORK_ERROR", message: "Couldn't reach the GuildDesk API. Check that the API is running.", correlation_id: null, details: [] }),
    );
    render(<AccountSettings />);
    await userEvent.type(await screen.findByRole("textbox", { name: "Username" }), "anas");
    await userEvent.click(screen.getByRole("button", { name: "Save username" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't reach the GuildDesk API");
  });
});

describe("AccountSettings: email", () => {
  it("asks for confirmation from the new address and does not claim the change is done", async () => {
    vi.mocked(api.auth.requestEmailChange).mockResolvedValue(undefined);
    render(<AccountSettings />);
    await userEvent.type(await screen.findByLabelText("New email address"), "new@example.com");
    await userEvent.type(screen.getAllByLabelText("Current password")[0], "my-password");
    await userEvent.click(screen.getByRole("button", { name: "Send confirmation link" }));

    expect(api.auth.requestEmailChange).toHaveBeenCalledWith("new@example.com", "my-password");
    expect(await screen.findByText(/We sent a confirmation link to new@example.com/)).toBeInTheDocument();
    expect(screen.getByText("me@example.com")).toBeInTheDocument(); // still the current address
    expect(screen.getAllByLabelText("Current password")[0]).toHaveValue(""); // password not kept
  });

  it("shows a wrong current password and a duplicate address as the server reports them", async () => {
    vi.mocked(api.auth.requestEmailChange)
      .mockRejectedValueOnce(apiError(422, "Current password is incorrect"))
      .mockRejectedValueOnce(apiError(409, "This email address is already used by another account in your organization"));
    render(<AccountSettings />);
    await userEvent.type(await screen.findByLabelText("New email address"), "x@example.com");
    await userEvent.type(screen.getAllByLabelText("Current password")[0], "pw");
    await userEvent.click(screen.getByRole("button", { name: "Send confirmation link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Current password is incorrect");

    await userEvent.type(screen.getAllByLabelText("Current password")[0], "pw");
    await userEvent.click(screen.getByRole("button", { name: "Send confirmation link" }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("already used by another account in your organization"),
    );
  });

  it("confirms with the code and shows the new address", async () => {
    vi.mocked(api.auth.confirmEmailChange).mockResolvedValue({ ...PROFILE, email: "new@example.com" });
    render(<AccountSettings initialEmailChangeToken="code-from-the-email-1234" />);
    expect(await screen.findByLabelText("Confirmation code from the email")).toHaveValue("code-from-the-email-1234");
    expect(screen.getByText(/Press “Confirm new email” to finish/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Confirm new email" }));

    expect(api.auth.confirmEmailChange).toHaveBeenCalledWith("code-from-the-email-1234");
    expect(await screen.findByText(/Your email address is now new@example.com/)).toBeInTheDocument();
    expect(screen.queryByText(/Press “Confirm new email” to finish/)).not.toBeInTheDocument();
  });

  it("shows an expired or invalid code", async () => {
    vi.mocked(api.auth.confirmEmailChange).mockRejectedValue(apiError(422, "Email change token has expired"));
    render(<AccountSettings initialEmailChangeToken="old-code-1234567890" />);
    await userEvent.click(await screen.findByRole("button", { name: "Confirm new email" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Email change token has expired");
  });
});

describe("AccountSettings: password", () => {
  async function fill(current: string, next: string, again: string) {
    const [, current_] = await screen.findAllByLabelText("Current password");
    await userEvent.type(current_, current);
    await userEvent.type(screen.getByLabelText("New password"), next);
    await userEvent.type(screen.getByLabelText("Confirm new password"), again);
    await userEvent.click(screen.getByRole("button", { name: "Change password" }));
  }

  it("changes the password, clears the fields and says other devices were signed out", async () => {
    vi.mocked(api.auth.changePassword).mockResolvedValue(undefined);
    render(<AccountSettings />);
    await fill("old-pass", "New-Pass-123!", "New-Pass-123!");

    expect(api.auth.changePassword).toHaveBeenCalledWith("old-pass", "New-Pass-123!");
    expect(await screen.findByText("Password changed. Your other devices were signed out.")).toBeInTheDocument();
    expect(screen.getByLabelText("New password")).toHaveValue("");
  });

  it("does not send mismatched new passwords", async () => {
    render(<AccountSettings />);
    await fill("old-pass", "New-Pass-123!", "Different-1!");

    expect(api.auth.changePassword).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent("The new passwords don't match.");
  });

  it("shows the policy violation reported by the server", async () => {
    vi.mocked(api.auth.changePassword).mockRejectedValue(apiError(422, "Password must be at least 12 characters"));
    render(<AccountSettings />);
    await fill("old-pass", "short", "short");
    expect(await screen.findByRole("alert")).toHaveTextContent("Password must be at least 12 characters");
  });
});

describe("email-change links", () => {
  it("takes the token from the URL once and removes it from the address bar", () => {
    window.history.replaceState(null, "", "/settings?email_change_token=abc123xyz&tab=1#top");
    expect(takeEmailChangeTokenFromUrl()).toBe("abc123xyz");
    expect(window.location.search).toBe("?tab=1");
    expect(window.location.hash).toBe("#top");
    expect(takeEmailChangeTokenFromUrl()).toBe("");
  });
});
