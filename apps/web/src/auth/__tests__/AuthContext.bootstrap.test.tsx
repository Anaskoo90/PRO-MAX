import { StrictMode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const getMyProfile = vi.fn();
const refresh = vi.fn();

vi.mock("../../api/apiClient", () => ({
  setAccessToken: vi.fn(),
  api: { auth: { getMyProfile: (...a: unknown[]) => getMyProfile(...a), refresh: (...a: unknown[]) => refresh(...a) } },
}));

import { AuthProvider, useAuth } from "../AuthContext";

const STORAGE_KEY = "guilddesk.auth.session";

function Probe() {
  const { status, user } = useAuth();
  return <div data-testid="state">{status}:{user?.email ?? "-"}</div>;
}

function seedExpiredAccessToken(): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify({ accessToken: "expired", refreshToken: "refresh-0" }));
}

describe("AuthProvider bootstrap refresh", () => {
  beforeEach(() => {
    localStorage.clear();
    getMyProfile.mockReset();
    refresh.mockReset();
  });

  it("spends the stored refresh token exactly once even under React StrictMode's double effect", async () => {
    seedExpiredAccessToken();
    getMyProfile
      .mockRejectedValueOnce(new Error("401")) // StrictMode effect run 1
      .mockRejectedValueOnce(new Error("401")) // StrictMode effect run 2
      .mockResolvedValue({ id: "u1", email: "me@example.com" });
    refresh.mockResolvedValue({ access_token: "access-1", refresh_token: "refresh-1" });

    render(
      <StrictMode>
        <AuthProvider>
          <Probe />
        </AuthProvider>
      </StrictMode>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledWith("refresh-0");
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY)!).refreshToken).toBe("refresh-1");
  });

  it("signs the user out only when the refresh itself fails", async () => {
    seedExpiredAccessToken();
    getMyProfile.mockRejectedValue(new Error("401"));
    refresh.mockRejectedValue(new Error("404"));

    render(
      <StrictMode>
        <AuthProvider>
          <Probe />
        </AuthProvider>
      </StrictMode>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("anonymous:-"));
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("does not call refresh at all while the stored access token is still valid", async () => {
    seedExpiredAccessToken();
    getMyProfile.mockResolvedValue({ id: "u1", email: "me@example.com" });

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));
    expect(refresh).not.toHaveBeenCalled();
  });
});
