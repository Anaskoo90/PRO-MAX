import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { UserProfile } from "@guilddesk/api-client";
import { api, setAccessToken, setUnauthorizedHandler } from "../api/apiClient";
import { createRefreshCoordinator } from "./refreshCoordinator";

// Where older builds stored { accessToken, refreshToken }. Read once, to migrate the login into the
// HttpOnly cookie, and always deleted: no credential is kept in web storage any more.
export const LEGACY_STORAGE_KEY = "guilddesk.auth.session";

type AuthStatus = "loading" | "authenticated" | "anonymous";

interface AuthState {
  status: AuthStatus;
  user: UserProfile | null;
}

export interface LoginOutcome {
  requiresMfa: boolean;
  mfaChallengeToken?: string;
}

interface AuthContextValue extends AuthState {
  login(orgSlug: string, email: string, password: string): Promise<LoginOutcome>;
  completeMfaChallenge(challengeToken: string, code: string): Promise<void>;
  logout(): Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function takeLegacyRefreshToken(): string | undefined {
  try {
    const raw = localStorage.getItem(LEGACY_STORAGE_KEY);
    localStorage.removeItem(LEGACY_STORAGE_KEY);
    if (!raw) return undefined;
    const parsed = JSON.parse(raw) as { refreshToken?: unknown };
    return typeof parsed.refreshToken === "string" && parsed.refreshToken ? parsed.refreshToken : undefined;
  } catch {
    return undefined; // storage unavailable or corrupt: nothing to migrate
  }
}

// One coordinator for the whole page: every refresh goes through it (see refreshCoordinator.ts).
const refreshSession = createRefreshCoordinator({
  callRefresh: (legacyRefreshToken) => api.auth.refresh(legacyRefreshToken),
  get locks() {
    return typeof navigator !== "undefined" ? navigator.locks : undefined;
  },
});

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading", user: null });

  const signedOut = useCallback(() => {
    setAccessToken(null);
    setState({ status: "anonymous", user: null });
  }, []);

  const establishSession = useCallback(async (accessToken: string): Promise<void> => {
    setAccessToken(accessToken);
    const user = await api.auth.getMyProfile();
    setState({ status: "authenticated", user });
  }, []);

  // A request answered 401 (access token expired after 15 minutes, or revoked): rotate the cookie
  // once and let the client retry. A failed rotation means the login is over.
  useEffect(() => {
    setUnauthorizedHandler(async () => {
      try {
        const tokens = await refreshSession();
        setAccessToken(tokens.access_token);
        return true;
      } catch {
        signedOut();
        return false;
      }
    });
    return () => setUnauthorizedHandler(undefined);
  }, [signedOut]);

  // Page load: the access token died with the previous page; the HttpOnly cookie (if any) is the
  // login. One refresh tells which - migrating an old stored token into the cookie on the way.
  useEffect(() => {
    let cancelled = false;
    const legacyRefreshToken = takeLegacyRefreshToken();
    (async () => {
      try {
        const tokens = await refreshSession(legacyRefreshToken);
        if (cancelled) return;
        await establishSession(tokens.access_token);
      } catch {
        if (!cancelled) signedOut();
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [establishSession, signedOut]);

  const login = useCallback(
    async (orgSlug: string, email: string, password: string): Promise<LoginOutcome> => {
      const result = await api.auth.login({ org_slug: orgSlug, email, password });
      if (result.kind === "mfa_challenge") {
        return { requiresMfa: true, mfaChallengeToken: result.challenge.mfa_challenge_token };
      }
      await establishSession(result.tokens.access_token);
      return { requiresMfa: false };
    },
    [establishSession],
  );

  const completeMfaChallenge = useCallback(
    async (challengeToken: string, code: string): Promise<void> => {
      const tokens = await api.auth.verifyMfaChallenge({ challenge_token: challengeToken, code });
      await establishSession(tokens.access_token);
    },
    [establishSession],
  );

  const logout = useCallback(async (): Promise<void> => {
    try {
      await api.auth.logout(); // the server revokes the login and clears the cookie
    } catch {
      // Already signed out server-side (expired, revoked): local sign-out still proceeds.
    }
    signedOut();
  }, [signedOut]);

  const value = useMemo<AuthContextValue>(
    () => ({ ...state, login, completeMfaChallenge, logout }),
    [state, login, completeMfaChallenge, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}
