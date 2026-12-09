import { describe, expect, it, vi } from "vitest";
import {
  REFRESH_LOCK_NAME,
  createRefreshCoordinator,
  type LockManagerLike,
  type RefreshedTokens,
} from "../refreshCoordinator";

// A faithful stand-in for navigator.locks: callbacks for the same name run strictly one after
// another (exclusive mode), shared by every "tab" given the same instance.
function fakeLocks(): LockManagerLike & { calls: string[] } {
  let tail: Promise<unknown> = Promise.resolve();
  const calls: string[] = [];
  return {
    calls,
    request<T>(name: string, callback: () => Promise<T>): Promise<T> {
      calls.push(name);
      const run = tail.then(callback, callback);
      tail = run.catch(() => undefined);
      return run;
    },
  };
}

// The server side of the cookie: a refresh rotates it; presenting a rotated value is a replay.
function cookieServer() {
  let cookie = 0;
  let inFlight = 0;
  let maxConcurrent = 0;
  const presented: number[] = [];
  return {
    presented,
    get maxConcurrent() {
      return maxConcurrent;
    },
    async refresh(): Promise<RefreshedTokens> {
      const sent = cookie; // the browser attaches whatever cookie it holds right now
      presented.push(sent);
      inFlight += 1;
      maxConcurrent = Math.max(maxConcurrent, inFlight);
      await new Promise((r) => setTimeout(r, 5));
      inFlight -= 1;
      if (sent !== cookie) throw new Error("replay: family revoked");
      cookie += 1; // Set-Cookie with the next value, stored before the lock is released
      return { access_token: `access-${cookie}` };
    },
  };
}

describe("refresh coordinator (cookie mode)", () => {
  it("shares one in-flight rotation between concurrent callers in a tab (StrictMode double effect)", async () => {
    const callRefresh = vi.fn(async () => ({ access_token: "access-1" }));
    const refresh = createRefreshCoordinator({ callRefresh, locks: null });

    const [a, b] = await Promise.all([refresh(), refresh()]);

    expect(a).toEqual(b);
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("serializes rotations across tabs so no tab ever presents an already-rotated cookie", async () => {
    const server = cookieServer();
    const locks = fakeLocks();
    const tabA = createRefreshCoordinator({ callRefresh: () => server.refresh(), locks });
    const tabB = createRefreshCoordinator({ callRefresh: () => server.refresh(), locks });

    const results = await Promise.all([tabA(), tabB()]);

    expect(results.map((r) => r.access_token).sort()).toEqual(["access-1", "access-2"]);
    expect(server.presented).toEqual([0, 1]); // B waited and sent the cookie A's rotation set
    expect(server.maxConcurrent).toBe(1);
    expect(locks.calls).toEqual([REFRESH_LOCK_NAME, REFRESH_LOCK_NAME]);
  });

  it("without Web Locks two tabs can collide (documented limitation)", async () => {
    const server = cookieServer();
    const tabA = createRefreshCoordinator({ callRefresh: () => server.refresh(), locks: null });
    const tabB = createRefreshCoordinator({ callRefresh: () => server.refresh(), locks: null });

    const results = await Promise.allSettled([tabA(), tabB()]);

    expect(results.filter((r) => r.status === "rejected")).toHaveLength(1);
  });

  it("passes a legacy token through once, for migration", async () => {
    const callRefresh = vi.fn(async (_legacy?: string) => ({ access_token: "access-1" }));
    const refresh = createRefreshCoordinator({ callRefresh, locks: fakeLocks() });

    await refresh("legacy-refresh");

    expect(callRefresh).toHaveBeenCalledWith("legacy-refresh");
  });

  it("falls back to an unlocked rotation when the lock cannot be acquired", async () => {
    const locks: LockManagerLike = {
      request: () => Promise.reject(new DOMException("locks are not available here", "SecurityError")),
    };
    const callRefresh = vi.fn(async () => ({ access_token: "access-1" }));
    const refresh = createRefreshCoordinator({ callRefresh, locks });

    await expect(refresh()).resolves.toEqual({ access_token: "access-1" });
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("surfaces a failed refresh under the lock without retrying it (the cookie may be spent)", async () => {
    const callRefresh = vi.fn(async (): Promise<RefreshedTokens> => {
      throw new Error("404");
    });
    const refresh = createRefreshCoordinator({ callRefresh, locks: fakeLocks() });

    await expect(refresh()).rejects.toThrow("404");
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("starts a new rotation once the previous one settled", async () => {
    let n = 0;
    const callRefresh = vi.fn(async () => ({ access_token: `access-${++n}` }));
    const refresh = createRefreshCoordinator({ callRefresh, locks: null });

    await refresh();
    await refresh();

    expect(callRefresh).toHaveBeenCalledTimes(2);
  });
});
