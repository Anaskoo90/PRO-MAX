// Coordinates refresh-token rotation so that one logical refresh is exactly one request.
//
// The server treats a refresh token as single-use: presenting one that was already rotated is a
// replay and revokes the whole session family (strict policy, no grace window). Two refreshes
// racing with the same token - React StrictMode's double effect, two components, or two browser
// tabs reloading together - would therefore sign the user out. This module prevents that:
//
//   1. single-flight inside a tab: concurrent callers share one in-flight request;
//   2. the Web Locks API across tabs of the same origin: one tab at a time rotates, and the next
//      tab re-reads the shared storage inside the lock, finds the token it meant to spend already
//      rotated, and adopts the new tokens instead of spending the old one again.
//
// Not covered, by design: losing the response to a rotation that did reach the server (network
// failure), or a browser without Web Locks. In those cases the next attempt presents a token the
// server already rotated, and the user has to sign in again.

export const REFRESH_LOCK_NAME = "guilddesk.auth.refresh";

export interface StoredSession {
  accessToken: string;
  refreshToken: string;
}

export interface RefreshedTokens {
  access_token: string;
  refresh_token: string;
}

export interface LockManagerLike {
  request<T>(name: string, callback: () => Promise<T>): Promise<T>;
}

export interface CoordinatorDeps {
  readStored(): StoredSession | null;
  writeStored(session: StoredSession): void;
  callRefresh(refreshToken: string): Promise<RefreshedTokens>;
  /** navigator.locks where available; absent (or null) falls back to single-flight only. */
  locks?: LockManagerLike | null;
}

export function createRefreshCoordinator(deps: CoordinatorDeps): (spentRefreshToken: string) => Promise<StoredSession> {
  let inFlight: Promise<StoredSession> | null = null;

  const rotateOrAdopt = async (spentRefreshToken: string): Promise<StoredSession> => {
    const current = deps.readStored();
    // Another tab (or an earlier call) already rotated the token we meant to spend: adopt its result.
    if (current && current.refreshToken !== spentRefreshToken) return current;
    const tokens = await deps.callRefresh(spentRefreshToken);
    const next: StoredSession = { accessToken: tokens.access_token, refreshToken: tokens.refresh_token };
    // Persist BEFORE the lock is released so the next waiting tab sees the rotated token.
    deps.writeStored(next);
    return next;
  };

  return (spentRefreshToken: string): Promise<StoredSession> => {
    if (inFlight) return inFlight;
    const locks = deps.locks;
    const run = locks
      ? locks.request(REFRESH_LOCK_NAME, () => rotateOrAdopt(spentRefreshToken))
      : rotateOrAdopt(spentRefreshToken);
    const shared = run.finally(() => {
      if (inFlight === shared) inFlight = null;
    });
    inFlight = shared;
    return shared;
  };
}
