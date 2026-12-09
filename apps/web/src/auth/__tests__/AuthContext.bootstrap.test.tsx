import { StrictMode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const getMyProfile = vi.fn();
const refresh = vi.fn();
const logout = vi.fn();
const setAccessToken = vi.fn();
let unauthorizedHandler: (() => Promise<boolean>) | undefined;

vi.mock("../../api/apiClient", () => ({
  setAccessToken: (...a: unknown[]) => setAccessToken(...a),
  setUnauthorizedHandler: (h: (() => Promise<boolean>) | undefined) => {
    unauthorizedHandler = h;
  },
  api: {
    auth: {
      getMyProfile: (...a: unknown[]) => getMyProfile(...a),
      refresh: (...a: unknown[]) => refresh(...a),
      logout: (...a: unknown[]) => logout(...a),
    },
  },
}));

import { AuthProvider, LEGACY_STORAGE_KEY, useAuth } from "../AuthContext";

function Probe() {
  const { status, user, logout: signOut } = useAuth();
  return (
    <>
      <div data-testid="state">
        {status}:{user?.email ?? "-"}
      </div>
      <button onClick={() => void signOut()}>out</button>
    </>
  );
}

const ME = { id: "u1", email: "me@example.com" };

describe("AuthProvider (cookie sessions)", () => {
  beforeEach(() => {
    localStorage.clear();
    for (const fn of [getMyProfile, refresh, logout, setAccessToken]) fn.mockReset();
    unauthorizedHandler = undefined;
  });

  it("restores the login from the HttpOnly cookie with exactly one refresh, even under StrictMode", async () => {
    refresh.mockResolvedValue({ access_token: "access-1", refresh_token: null });
    getMyProfile.mockResolvedValue(ME);

    render(
      <StrictMode>
        <AuthProvider>
          <Probe />
        </AuthProvider>
      </StrictMode>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledWith(undefined); // the cookie carries the token
    expect(setAccessToken).toHaveBeenCalledWith("access-1");
  });

  it("never writes a credential to web storage", async () => {
    refresh.mockResolvedValue({ access_token: "access-1", refresh_token: null });
    getMyProfile.mockResolvedValue(ME);
    const setItem = vi.spyOn(Storage.prototype, "setItem");

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    setItem.mockRestore();
  });

  it("migrates a session stored by an older build into the cookie once, and deletes it", async () => {
    localStorage.setItem(LEGACY_STORAGE_KEY, JSON.stringify({ accessToken: "old-a", refreshToken: "old-r" }));
    refresh.mockResolvedValue({ access_token: "access-1", refresh_token: null });
    getMyProfile.mockResolvedValue(ME);

    render(
      <StrictMode>
        <AuthProvider>
          <Probe />
        </AuthProvider>
      </StrictMode>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledWith("old-r");
    expect(localStorage.getItem(LEGACY_STORAGE_KEY)).toBeNull();
  });

  it("is signed out when there is no valid cookie", async () => {
    refresh.mockRejectedValue(new Error("404"));

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("anonymous:-"));
    expect(getMyProfile).not.toHaveBeenCalled();
  });

  it("refreshes the access token on a 401 and signs out when the refresh fails", async () => {
    refresh.mockResolvedValueOnce({ access_token: "access-1", refresh_token: null });
    getMyProfile.mockResolvedValue(ME);
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));

    refresh.mockResolvedValueOnce({ access_token: "access-2", refresh_token: null });
    await expect(unauthorizedHandler!()).resolves.toBe(true);
    expect(setAccessToken).toHaveBeenLastCalledWith("access-2");

    refresh.mockRejectedValueOnce(new Error("404"));
    await expect(unauthorizedHandler!()).resolves.toBe(false);
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("anonymous:-"));
    expect(setAccessToken).toHaveBeenLastCalledWith(null);
  });

  it("logs out through the server (cookie) and forgets the access token", async () => {
    refresh.mockResolvedValue({ access_token: "access-1", refresh_token: null });
    getMyProfile.mockResolvedValue(ME);
    logout.mockResolvedValue(undefined);
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("authenticated:me@example.com"));

    screen.getByText("out").click();

    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("anonymous:-"));
    expect(logout).toHaveBeenCalledWith();
    expect(setAccessToken).toHaveBeenLastCalledWith(null);
  });
});
