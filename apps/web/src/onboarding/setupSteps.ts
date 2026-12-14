/**
 * The organization's first-time setup, read from saved data only.
 *
 * Every step's state comes from what the API returns: nothing is stored about the checklist itself.
 * A fact that could not be read (no permission, network error) is `null` and never counts as done.
 */

export type StepKey = "activated" | "discord" | "category" | "panel" | "team";
export type StepState = "done" | "todo" | "locked" | "unknown";

/** Permission keys ("resource:action") that the steps' actions need. */
export const STEP_PERMISSIONS: Partial<Record<StepKey, string>> = {
  discord: "discord:manage_integration",
  category: "ticket:manage_categories",
  team: "organization:invite_member",
};

/** A step only counts once everything it builds on is done. */
export const STEP_DEPENDS_ON: Record<StepKey, StepKey | null> = {
  activated: null,
  discord: "activated",
  category: "discord",
  panel: "category",
  team: "activated",
};

export const STEP_ORDER: StepKey[] = ["activated", "discord", "category", "panel", "team"];

/** The raw facts, each `true`/`false` when read, `null` when it couldn't be read. */
export type SetupFacts = Record<StepKey, boolean | null>;

export interface StepStatus {
  key: StepKey;
  state: StepState;
  /** The step's own action needs a permission this person doesn't have. */
  needsSomeoneElse: boolean;
  /** The step this one waits for, when it is locked. */
  waitsFor: StepKey | null;
}

export function computeSteps(facts: SetupFacts, permissions: ReadonlySet<string>): StepStatus[] {
  const states = {} as Record<StepKey, StepState>;
  for (const key of STEP_ORDER) {
    const prerequisite = STEP_DEPENDS_ON[key];
    if (prerequisite && states[prerequisite] !== "done") {
      states[key] = "locked";
    } else if (facts[key] === null) {
      states[key] = "unknown";
    } else {
      states[key] = facts[key] ? "done" : "todo";
    }
  }
  return STEP_ORDER.map((key) => {
    const permission = STEP_PERMISSIONS[key];
    return {
      key,
      state: states[key],
      needsSomeoneElse: Boolean(permission && !permissions.has(permission)),
      waitsFor: states[key] === "locked" ? STEP_DEPENDS_ON[key] : null,
    };
  });
}

export function isSetupComplete(steps: StepStatus[]): boolean {
  return steps.every((step) => step.state === "done");
}

/** Whoever can do at least one setup action sees the checklist. */
export function canSetUp(permissions: ReadonlySet<string>): boolean {
  return Object.values(STEP_PERMISSIONS).some((permission) => permission && permissions.has(permission));
}
