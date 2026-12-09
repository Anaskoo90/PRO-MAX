import { matchRoutes, type RouteObject } from "react-router-dom";
import { describe, expect, it } from "vitest";

// Mirrors the route table in src/App.tsx (pathless ProtectedRoute and
// AppShell layouts wrapping the authenticated pages).
const appRoutes: RouteObject[] = [
  { path: "/login" },
  {
    children: [
      {
        children: [
          { index: true },
          { path: "tickets" },
          { path: "members" },
          { path: "members/:userId" },
          { path: "roles" },
          { path: "invitations" },
          { path: "settings" },
        ],
      },
    ],
  },
];

// GHSA-x8j4-g9rr-8j87: react-router < 7.18.3 strips trailing slashes from
// the matched pathname with /(.)\/+$/, which is quadratic in V8 when a long
// run of slashes is followed by another character. The current route table
// never matches such a path, but any catch-all ("*") route - the usual way to
// add a 404 page - does, and then a crafted link freezes the tab
// (react-router 6.30.4: ~0.5 s at 40,000 slashes, ~2 s at 80,000).
const hostilePath = (slashes: number) => `/a${"/".repeat(slashes)}b`;

function timeMatch(routes: RouteObject[], path: string): number {
  const started = performance.now();
  matchRoutes(routes, path);
  return performance.now() - started;
}

describe("route matching", () => {
  it("matches every page in the route table", () => {
    for (const path of ["/login", "/", "/tickets", "/members", "/members/m1", "/roles", "/invitations", "/settings"]) {
      expect(matchRoutes(appRoutes, path), path).not.toBeNull();
    }
    expect(matchRoutes(appRoutes, "/members/m1")?.at(-1)?.params).toEqual({ userId: "m1" });
  });

  it("matches nothing for unknown paths", () => {
    for (const path of ["/no-such-page", "/members/m1/extra", "/login/x"]) {
      expect(matchRoutes(appRoutes, path), path).toBeNull();
    }
  });

  it("stays fast for long slash runs, including with a catch-all route (GHSA-x8j4)", () => {
    const withCatchAll: RouteObject[] = [...appRoutes, { path: "*" }];
    const path = hostilePath(80_000);
    // Linear matching takes a few milliseconds; the vulnerable version takes
    // seconds. The budget leaves wide room for slow CI machines.
    expect(timeMatch(appRoutes, path)).toBeLessThan(250);
    expect(timeMatch(withCatchAll, path)).toBeLessThan(250);
    expect(matchRoutes(withCatchAll, path)?.at(-1)?.params["*"]).toBe(path.slice(1));
  });
});
