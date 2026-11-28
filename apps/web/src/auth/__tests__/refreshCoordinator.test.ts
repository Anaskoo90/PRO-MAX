import { describe, expect, it, vi } from "vitest";
import {
  REFRESH_LOCK_NAME,
  createRefreshCoordinator,
  type CoordinatorDeps,
  type LockManagerLike,
  type RefreshedTokens,
  type StoredSession,
} from "../refreshCoordinator";

// A minimal, faithful stand-in for navigator.locks: callbacks for the same
// name run strictly one after another (exclusive mode), shared by every
// "tab" that is given the same instance.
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

function sharedStorage(initial: StoredSession | null) {
  let current = initial;
  return {
    readStored: () => current,
    writeStored: (s: StoredSession) => {
      current = s;
    },
    get value() {
      return current;
    },
  };
}

function tokens(n: number): RefreshedTokens {
  return { access_token: `access-${n}`, refresh_token: `refresh-${n}` };
}

function deps(over: Partial<CoordinatorDeps> & Pick<CoordinatorDeps, "callRefresh">): CoordinatorDeps {
  const storage = sharedStorage({ accessToken: "access-0", refreshToken: "refresh-0" });
  return { readStored: storage.readStored, writeStored: storage.writeStored, locks: null, ...over };
}

describe("refresh coordinator", () => {
  it("rotates once and persists the new tokens", async () => {
    const storage = sharedStorage({ accessToken: "access-0", refreshToken: "refresh-0" });
    const callRefresh = vi.fn(async () => tokens(1));
    const refresh = createRefreshCoordinator({ ...storage, callRefresh, locks: null, readStored: storage.readStored, writeStored: storage.writeStored });

    const result = await refresh("refresh-0");

    expect(result).toEqual({ accessToken: "access-1", refreshToken: "refresh-1" });
    expect(storage.value).toEqual(result);
    expect(callRefresh).toHaveBeenCalledTimes(1);
    expect(callRefresh).toHaveBeenCalledWith("refresh-0");
  });

  it("collapses concurrent calls in one tab into a single request (React StrictMode double effect)", async () => {
    let release!: (t: RefreshedTokens) => void;
    const callRefresh = vi.fn(() => new Promise<RefreshedTokens>((resolve) => (release = resolve)));
    const refresh = createRefreshCoordinator(deps({ callRefresh }));

    const first = refresh("refresh-0");
    const second = refresh("refresh-0");
    release(tokens(1));

    expect(await first).toEqual(await second);
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("two tabs spending the same token produce one request; the second adopts the rotated tokens", async () => {
    const storage = sharedStorage({ accessToken: "access-0", refreshToken: "refresh-0" });
    const locks = fakeLocks();
    const callRefresh = vi.fn(async () => tokens(1));
    const tabA = createRefreshCoordinator({ ...storage, callRefresh, locks });
    const tabB = createRefreshCoordinator({ ...storage, callRefresh, locks });

    const [a, b] = await Promise.all([tabA("refresh-0"), tabB("refresh-0")]);

    expect(callRefresh).toHaveBeenCalledTimes(1);
    expect(a).toEqual({ accessToken: "access-1", refreshToken: "refresh-1" });
    expect(b).toEqual(a);
    expect(locks.calls).toEqual([REFRESH_LOCK_NAME, REFRESH_LOCK_NAME]);
  });

  it("never spends a token that another tab has already rotated", async () => {
    const storage = sharedStorage({ accessToken: "access-9", refreshToken: "refresh-9" }); // rotated elsewhere
    const callRefresh = vi.fn(async () => tokens(1));
    const refresh = createRefreshCoordinator({ ...storage, callRefresh, locks: fakeLocks() });

    const result = await refresh("refresh-0"); // this tab still holds the old one

    expect(result).toEqual({ accessToken: "access-9", refreshToken: "refresh-9" });
    expect(callRefresh).not.toHaveBeenCalled();
  });

  it("works without the Web Locks API (single-flight only)", async () => {
    const callRefresh = vi.fn(async () => tokens(1));
    const refresh = createRefreshCoordinator(deps({ callRefresh, locks: undefined }));

    const [a, b] = await Promise.all([refresh("refresh-0"), refresh("refresh-0")]);

    expect(a).toEqual(b);
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("a failed refresh rejects every waiter and the next attempt tries again", async () => {
    const callRefresh = vi
      .fn<(t: string) => Promise<RefreshedTokens>>()
      .mockRejectedValueOnce(new Error("404"))
      .mockResolvedValueOnce(tokens(1));
    const refresh = createRefreshCoordinator(deps({ callRefresh, locks: fakeLocks() }));

    const [x, y] = await Promise.allSettled([refresh("refresh-0"), refresh("refresh-0")]);
    expect(x.status).toBe("rejected");
    expect(y.status).toBe("rejected");

    await expect(refresh("refresh-0")).resolves.toEqual({ accessToken: "access-1", refreshToken: "refresh-1" });
    expect(callRefresh).toHaveBeenCalledTimes(2);
  });

  it("persists the rotated tokens before the lock is released so the next waiter can adopt them", async () => {
    const storage = sharedStorage({ accessToken: "access-0", refreshToken: "refresh-0" });
    const order: string[] = [];
    const locks = fakeLocks();
    const callRefresh = vi.fn(async () => {
      order.push("api");
      return tokens(1);
    });
    const writeStored = (s: StoredSession) => {
      order.push("write");
      storage.writeStored(s);
    };
    const tabA = createRefreshCoordinator({ readStored: storage.readStored, writeStored, callRefresh, locks });
    const tabB = createRefreshCoordinator({ readStored: storage.readStored, writeStored, callRefresh, locks });

    await Promise.all([tabA("refresh-0"), tabB("refresh-0")]);

    expect(order).toEqual(["api", "write"]); // B never called the API and never wrote
  });

  // --- review additions ---------------------------------------------------------------------

  it("falls back to an unlocked rotation when the lock cannot be acquired (e.g. SecurityError)", async () => {
    const locks: LockManagerLike = {
      request: () => Promise.reject(new DOMException("locks are not available here", "SecurityError")),
    };
    const callRefresh = vi.fn(async () => tokens(1));
    const refresh = createRefreshCoordinator(deps({ callRefresh, locks }));

    await expect(refresh("refresh-0")).resolves.toEqual({ accessToken: "access-1", refreshToken: "refresh-1" });
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("falls back to an unlocked rotation when locks.request throws synchronously", async () => {
    const locks: LockManagerLike = {
      request: () => {
        throw new Error("synchronous failure");
      },
    };
    const callRefresh = vi.fn(async () => tokens(1));
    const refresh = createRefreshCoordinator(deps({ callRefresh, locks }));

    await expect(refresh("refresh-0")).resolves.toEqual({ accessToken: "access-1", refreshToken: "refresh-1" });
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });

  it("surfaces a failure of the refresh itself under a lock and does not spend the token twice", async () => {
    const callRefresh = vi.fn(async (): Promise<RefreshedTokens> => {
      throw new Error("404");
    });
    const refresh = createRefreshCoordinator(deps({ callRefresh, locks: fakeLocks() }));

    await expect(refresh("refresh-0")).rejects.toThrow("404");
    expect(callRefresh).toHaveBeenCalledTimes(1); // the lock fallback must not retry a real failure
  });

  it("does not stay stuck when reading the shared storage throws", async () => {
    const storage = sharedStorage({ accessToken: "access-0", refreshToken: "refresh-0" });
    let broken = true;
    const callRefresh = vi.fn(async () => tokens(1));
    const refresh = createRefreshCoordinator({
      readStored: () => {
        if (broken) throw new Error("storage unavailable");
        return storage.readStored();
      },
      writeStored: storage.writeStored,
      callRefresh,
      locks: null,
    });

    await expect(refresh("refresh-0")).rejects.toThrow("storage unavailable");
    broken = false;
    await expect(refresh("refresh-0")).resolves.toEqual({ accessToken: "access-1", refreshToken: "refresh-1" });
  });

  it("a caller arriving while a refresh is in flight shares it, whichever token it holds", async () => {
    let release!: (t: RefreshedTokens) => void;
    const callRefresh = vi.fn(() => new Promise<RefreshedTokens>((resolve) => (release = resolve)));
    const refresh = createRefreshCoordinator(deps({ callRefresh }));

    const first = refresh("refresh-0");
    const second = refresh("some-other-token");
    release(tokens(1));

    expect(await second).toEqual(await first);
    expect(callRefresh).toHaveBeenCalledTimes(1);
  });
});
