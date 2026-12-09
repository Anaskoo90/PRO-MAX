// Coordinates refresh-token rotation so that one logical refresh is exactly one request.
//
// The refresh token lives in an HttpOnly cookie that this code cannot read (cookie mode, see
// services/platform/app/identity/presentation/browser_session.py). The server treats a refresh
// token as single-use: presenting one that was already rotated is a replay and revokes the whole
// login (strict policy, no grace window). Two refreshes sent with the same cookie - React
// StrictMode's double effect, two components, or two tabs reloading together - would therefore
// sign the user out. This module prevents that:
//
//   1. single-flight inside a tab: concurrent callers share one in-flight request;
//   2. the Web Locks API across tabs of the same origin: one tab at a time rotates. The browser
//      stores the rotated cookie before the lock is released, so the next tab's refresh already
//      carries the new cookie.
//
// Not covered, by design: losing the response to a rotation that did reach the server (network
// failure), or a browser without a working Web Locks API (only single-flight then applies). In
// those cases the next attempt presents a cookie the server already rotated, and the user has to
// sign in again.

export const REFRESH_LOCK_NAME = "guilddesk.auth.refresh";

export interface RefreshedTokens {
  access_token: string;
}

export interface LockManagerLike {
  request<T>(name: string, callback: () => Promise<T>): Promise<T>;
}

export interface CoordinatorDeps {
  /** One rotation request. `legacyRefreshToken` migrates an old stored token into the cookie. */
  callRefresh(legacyRefreshToken?: string): Promise<RefreshedTokens>;
  /** navigator.locks where available; absent (or null) falls back to single-flight only. */
  locks?: LockManagerLike | null;
}

export function createRefreshCoordinator(
  deps: CoordinatorDeps,
): (legacyRefreshToken?: string) => Promise<RefreshedTokens> {
  let inFlight: Promise<RefreshedTokens> | null = null;

  const rotateUnderLock = async (legacyRefreshToken?: string): Promise<RefreshedTokens> => {
    const locks = deps.locks;
    if (!locks) return deps.callRefresh(legacyRefreshToken);
    let entered = false;
    try {
      return await locks.request(REFRESH_LOCK_NAME, () => {
        entered = true;
        return deps.callRefresh(legacyRefreshToken);
      });
    } catch (error) {
      // A failure of the refresh itself (callback ran) is surfaced as is: never retried, because the
      // server may already have rotated the cookie. If the callback never ran the lock itself could
      // not be acquired (e.g. SecurityError in a restricted context): behave as if Web Locks were absent.
      if (entered) throw error;
      return deps.callRefresh(legacyRefreshToken);
    }
  };

  return (legacyRefreshToken?: string): Promise<RefreshedTokens> => {
    if (inFlight) return inFlight;
    const shared = rotateUnderLock(legacyRefreshToken).finally(() => {
      if (inFlight === shared) inFlight = null;
    });
    inFlight = shared;
    return shared;
  };
}
