import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    auth: {
      getMyProfile: vi.fn(),
      refresh: vi.fn(),
    },
  },
  setAccessToken: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
}));

import { api } from "../../api/apiClient";
import { AuthProvider } from "../AuthContext";
import { ProtectedRoute } from "../ProtectedRoute";

const STORAGE_KEY = "guilddesk.auth.session";

beforeEach(() => {
  localStorage.clear();
  vi.mocked(api.auth.getMyProfile).mockReset();
  vi.mocked(api.auth.refresh).mockReset();
});

function renderProtected() {
  return render(
    <MemoryRouter initialEntries={["/protected"]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<div>Login page</div>} />
          <Route element={<ProtectedRoute />}>
            <Route path="/protected" element={<div>Secret content</div>} />
          </Route>
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("ProtectedRoute", () => {
  it("redirects to /login when there is no valid session cookie", async () => {
    vi.mocked(api.auth.refresh).mockRejectedValue(new Error("404"));

    renderProtected();

    expect(await screen.findByText("Login page")).toBeInTheDocument();
  });

  it("renders the protected content once the cookie restored the session", async () => {
    vi.mocked(api.auth.refresh).mockResolvedValue({
      access_token: "fresh",
      refresh_token: null,
      token_type: "Bearer",
      expires_in_seconds: 900,
    });
    vi.mocked(api.auth.getMyProfile).mockResolvedValue({
      id: "u1",
      org_id: "o1",
      email: "a@b.com",
      display_name: "A",
      status: "active",
      mfa_enabled: false,
    });

    renderProtected();

    expect(await screen.findByText("Secret content")).toBeInTheDocument();
    expect(api.auth.refresh).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
  });
});
