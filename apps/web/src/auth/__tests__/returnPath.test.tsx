import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    auth: {
      login: vi.fn().mockResolvedValue({
        kind: "tokens",
        tokens: { access_token: "a", refresh_token: "r", token_type: "Bearer", expires_in_seconds: 900 },
      }),
      verifyMfaChallenge: vi.fn(),
      getMyProfile: vi.fn().mockResolvedValue({
        id: "u1", org_id: "o1", email: "a@b.com", display_name: "A", status: "active", mfa_enabled: false,
      }),
      logout: vi.fn(),
      refresh: vi.fn().mockRejectedValue(new Error("404")),
    },
  },
  setAccessToken: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
}));

import { AuthProvider } from "../AuthContext";
import { LoginPage } from "../LoginPage";
import { returnPathFromState } from "../returnPath";

describe("returnPathFromState", () => {
  it("keeps an in-app path with its query and hash", () => {
    expect(
      returnPathFromState({ from: { pathname: "/settings", search: "?email_change_token=abc", hash: "#x" } }),
    ).toBe("/settings?email_change_token=abc#x");
  });

  it.each([
    [null],
    [undefined],
    [{}],
    [{ from: { pathname: "https://evil.example/" } }],
    [{ from: { pathname: "//evil.example/settings" } }],
    [{ from: { pathname: "/\\evil.example" } }],
    [{ from: { pathname: "/login" } }],
    [{ from: { pathname: 42 } }],
  ])("falls back to / for %j", (state) => {
    expect(returnPathFromState(state)).toBe("/");
  });
});

function Where() {
  const location = useLocation();
  return <div>at {location.pathname + location.search}</div>;
}

describe("LoginPage return path", () => {
  it("returns to the page the user was sent from (an emailed link) after signing in", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/login", state: { from: { pathname: "/settings", search: "?email_change_token=tok123" } } },
        ]}
      >
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="*" element={<Where />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>,
    );
    await user.type(screen.getByLabelText(/^organization$/i), "acme");
    await user.type(screen.getByLabelText(/email/i), "a@b.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("at /settings?email_change_token=tok123")).toBeInTheDocument();
  });
});
