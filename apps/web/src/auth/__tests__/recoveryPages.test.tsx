import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    auth: {
      verifyEmail: vi.fn(),
      requestVerificationEmail: vi.fn(),
      requestPasswordReset: vi.fn(),
      findMyOrganizations: vi.fn(),
      resetPassword: vi.fn(),
      login: vi.fn(),
      verifyMfaChallenge: vi.fn(),
      getMyProfile: vi.fn(),
      logout: vi.fn(),
      refresh: vi.fn().mockRejectedValue(new Error("404")),
    },
  },
  setAccessToken: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
}));

import { ApiRequestError } from "@guilddesk/api-client";
import { api } from "../../api/apiClient";
import { AuthProvider } from "../AuthContext";
import { LoginPage } from "../LoginPage";
import { FindOrganizationPage } from "../FindOrganizationPage";
import { ResetPasswordPage } from "../ResetPasswordPage";
import { VerifyEmailPage } from "../VerifyEmailPage";

function apiError(status: number, message: string) {
  return new ApiRequestError(status, { code: "X", message, correlation_id: "c", details: [] });
}

function at(url: string, state?: unknown) {
  window.history.replaceState(null, "", url);
  return render(
    <MemoryRouter initialEntries={[{ pathname: new URL(url, "http://x").pathname, state }]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/verify-email" element={<VerifyEmailPage />} />
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route path="/find-organization" element={<FindOrganizationPage />} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => window.history.replaceState(null, "", "/"));

describe("VerifyEmailPage", () => {
  it("verifies only after a click, removes the token from the address bar, then offers sign-in", async () => {
    vi.mocked(api.auth.verifyEmail).mockResolvedValue();
    at("/verify-email?token=tok-from-email-123");
    expect(window.location.search).toBe("");
    expect(api.auth.verifyEmail).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole("button", { name: "Verify my email" }));
    expect(api.auth.verifyEmail).toHaveBeenCalledWith("tok-from-email-123");
    expect(await screen.findByRole("status")).toHaveTextContent("Your email address is verified");
    expect(screen.getByRole("link", { name: "Go to sign in" })).toHaveAttribute("href", "/login");
  });

  it("shows why a link failed and offers a new one", async () => {
    vi.mocked(api.auth.verifyEmail).mockRejectedValue(apiError(422, "Email verification token has expired"));
    vi.mocked(api.auth.requestVerificationEmail).mockResolvedValue();
    at("/verify-email?token=old-token-1234567");
    await userEvent.click(await screen.findByRole("button", { name: "Verify my email" }));
    expect(await screen.findByText("Email verification token has expired")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Organization"), "acme");
    await userEvent.type(screen.getByLabelText("Email"), "me@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Send verification link" }));
    expect(api.auth.requestVerificationEmail).toHaveBeenCalledWith("acme", "me@example.com");
    expect(await screen.findByRole("status")).toHaveTextContent("If an account with that email is waiting");
  });

  it("without a token, asks for a new link with the details from the sign-in page filled in", async () => {
    vi.mocked(api.auth.requestVerificationEmail).mockResolvedValue();
    at("/verify-email", { orgSlug: "acme", email: "me@example.com" });
    expect(await screen.findByLabelText("Organization")).toHaveValue("acme");
    expect(screen.getByLabelText("Email")).toHaveValue("me@example.com");
    expect(screen.queryByRole("button", { name: "Verify my email" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Send verification link" }));
    expect(api.auth.requestVerificationEmail).toHaveBeenCalledWith("acme", "me@example.com");
  });

  it("shows the rate-limit message", async () => {
    vi.mocked(api.auth.requestVerificationEmail).mockRejectedValue(apiError(403, "Too many attempts; try again later"));
    at("/verify-email", { orgSlug: "acme", email: "me@example.com" });
    await userEvent.click(await screen.findByRole("button", { name: "Send verification link" }));
    expect(await screen.findByText("Too many attempts; try again later")).toBeInTheDocument();
  });
});

describe("ResetPasswordPage", () => {
  it("asks for a reset link by organization slug and email", async () => {
    vi.mocked(api.auth.requestPasswordReset).mockResolvedValue();
    at("/reset-password");
    await userEvent.type(await screen.findByLabelText("Organization"), "acme");
    await userEvent.type(screen.getByLabelText("Email"), "me@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Send reset link" }));
    expect(api.auth.requestPasswordReset).toHaveBeenCalledWith("acme", "me@example.com");
    expect(await screen.findByRole("status")).toHaveTextContent("If an account with that email exists");
  });

  it("sets the new password from the emailed link", async () => {
    vi.mocked(api.auth.resetPassword).mockResolvedValue();
    at("/reset-password?token=reset-tok-1234567");
    expect(window.location.search).toBe("");
    await userEvent.type(await screen.findByLabelText("New password"), "Brand-New-Passphrase-1!");
    await userEvent.type(screen.getByLabelText("Confirm new password"), "Brand-New-Passphrase-1!");
    await userEvent.click(screen.getByRole("button", { name: "Set new password" }));
    expect(api.auth.resetPassword).toHaveBeenCalledWith("reset-tok-1234567", "Brand-New-Passphrase-1!");
    expect(await screen.findByRole("status")).toHaveTextContent("Your password has been reset");
  });

  it("refuses mismatched passwords without calling the API, and shows policy errors", async () => {
    vi.mocked(api.auth.resetPassword).mockRejectedValue(apiError(422, "Password must be at least 12 characters"));
    at("/reset-password?token=reset-tok-1234567");
    await userEvent.type(await screen.findByLabelText("New password"), "abc");
    await userEvent.type(screen.getByLabelText("Confirm new password"), "abd");
    await userEvent.click(screen.getByRole("button", { name: "Set new password" }));
    expect(await screen.findByText("The new passwords don't match.")).toBeInTheDocument();
    expect(api.auth.resetPassword).not.toHaveBeenCalled();
    await userEvent.clear(screen.getByLabelText("Confirm new password"));
    await userEvent.type(screen.getByLabelText("Confirm new password"), "abc");
    await userEvent.click(screen.getByRole("button", { name: "Set new password" }));
    expect(await screen.findByText("Password must be at least 12 characters")).toBeInTheDocument();
  });
});

describe("LoginPage recovery links", () => {
  it("links to password reset and verification, and explains an unverified account", async () => {
    vi.mocked(api.auth.login).mockRejectedValue(
      apiError(422, "Account status 'pending_verification' does not permit login"),
    );
    at("/login");
    expect(await screen.findByRole("link", { name: "Forgot your password?" })).toHaveAttribute("href", "/reset-password");
    expect(screen.getByRole("link", { name: "Didn't get the verification email?" })).toHaveAttribute("href", "/verify-email");
    await userEvent.type(screen.getByLabelText(/^organization$/i), "acme");
    await userEvent.type(screen.getByLabelText(/email/i), "me@example.com");
    await userEvent.type(screen.getByLabelText(/password/i), "whatever");
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByRole("link", { name: "Send a new verification link" })).toHaveAttribute("href", "/verify-email");
  });
});

describe("FindOrganizationPage", () => {
  it("is linked from the sign-in page and carries the typed email along", async () => {
    at("/login");
    await userEvent.type(await screen.findByLabelText(/email/i), "me@example.com");
    await userEvent.click(screen.getByRole("link", { name: "Forgot your organization?" }));
    expect(await screen.findByRole("heading", { name: "Find your organization" })).toBeInTheDocument();
    expect(screen.getByLabelText("Email")).toHaveValue("me@example.com");
  });

  it("sends the request and shows the same message whatever the answer", async () => {
    vi.mocked(api.auth.findMyOrganizations).mockResolvedValue();
    at("/find-organization");
    await userEvent.type(await screen.findByLabelText("Email"), "me@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Email me my organizations" }));
    expect(api.auth.findMyOrganizations).toHaveBeenCalledWith("me@example.com");
    expect(await screen.findByRole("status")).toHaveTextContent("If this address has a GuildDesk account");
  });

  it("shows the rate-limit message", async () => {
    vi.mocked(api.auth.findMyOrganizations).mockRejectedValue(apiError(403, "Too many attempts; try again later"));
    at("/find-organization");
    await userEvent.type(await screen.findByLabelText("Email"), "me@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Email me my organizations" }));
    expect(await screen.findByText("Too many attempts; try again later")).toBeInTheDocument();
  });
});
