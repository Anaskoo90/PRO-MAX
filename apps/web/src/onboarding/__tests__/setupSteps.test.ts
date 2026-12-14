import { describe, expect, it } from "vitest";
import { canSetUp, computeSteps, isSetupComplete, type SetupFacts } from "../setupSteps";

const ALL = new Set(["discord:manage_integration", "ticket:manage_categories", "organization:invite_member"]);
const facts = (overrides: Partial<SetupFacts> = {}): SetupFacts => ({
  activated: true, discord: false, category: false, panel: false, team: false, ...overrides,
});
const states = (f: SetupFacts, perms = ALL) => Object.fromEntries(computeSteps(f, perms).map((s) => [s.key, s.state]));

describe("computeSteps", () => {
  it("a new organization: activation done, Discord to do, the rest of the Discord chain locked", () => {
    expect(states(facts())).toEqual({
      activated: "done", discord: "todo", category: "locked", panel: "locked", team: "todo",
    });
  });

  it("a step never counts before the one it builds on, even if its own data says so", () => {
    // e.g. old tickets remain after the server was unlinked
    expect(states(facts({ discord: false, category: true, panel: true }))).toMatchObject({
      discord: "todo", category: "locked", panel: "locked",
    });
    const panel = computeSteps(facts({ discord: true, category: false, panel: true }), ALL).find((s) => s.key === "panel");
    expect(panel).toMatchObject({ state: "locked", waitsFor: "category" });
  });

  it("an inactive account or organization locks everything after it", () => {
    expect(states(facts({ activated: false, discord: true, team: true }))).toEqual({
      activated: "todo", discord: "locked", category: "locked", panel: "locked", team: "locked",
    });
  });

  it("a fact that couldn't be read is 'unknown', never done", () => {
    expect(states(facts({ discord: null }))).toMatchObject({ discord: "unknown", category: "locked" });
    expect(isSetupComplete(computeSteps(facts({ discord: true, category: true, panel: true, team: null }), ALL))).toBe(false);
  });

  it("is complete only when all five steps are done", () => {
    const all = facts({ discord: true, category: true, panel: true, team: true });
    expect(isSetupComplete(computeSteps(all, ALL))).toBe(true);
    expect(isSetupComplete(computeSteps({ ...all, panel: false }, ALL))).toBe(false);
  });

  it("marks the steps this person can't do themselves", () => {
    const steps = computeSteps(facts(), new Set(["organization:invite_member"]));
    expect(steps.find((s) => s.key === "discord")?.needsSomeoneElse).toBe(true);
    expect(steps.find((s) => s.key === "team")?.needsSomeoneElse).toBe(false);
    expect(steps.find((s) => s.key === "activated")?.needsSomeoneElse).toBe(false);
  });
});

describe("canSetUp", () => {
  it("needs at least one setup permission", () => {
    expect(canSetUp(new Set())).toBe(false);
    expect(canSetUp(new Set(["ticket:read", "task:read"]))).toBe(false);
    expect(canSetUp(new Set(["organization:invite_member"]))).toBe(true);
  });
});
