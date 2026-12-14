import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import type { UserProfile } from "@guilddesk/api-client";
import { T, tr } from "../i18n/I18n";
import styles from "./GettingStarted.module.css";
import { loadMyPermissions, loadSetupFacts } from "./loadSetup";
import { canSetUp, computeSteps, isSetupComplete, type StepKey, type StepStatus } from "./setupSteps";

interface StepText {
  title: string;
  hint: string;
  command?: string;
  to: string;
  action: string;
}

const TEXT: Record<StepKey, StepText> = {
  activated: {
    title: "Activate your account and organization",
    hint: "Your email is verified and your organization is active.",
    to: "/settings", action: "Open settings",
  },
  discord: {
    title: "Connect your Discord server",
    hint: "Add the GuildDesk bot to your server, then enter the setup code there with",
    command: "/guilddesk-setup",
    to: "/discord", action: "Open Discord setup",
  },
  category: {
    title: "Create a ticket category with a staff role",
    hint: "Choose the Discord category for ticket channels and the role that answers them.",
    to: "/discord", action: "Set up categories",
  },
  panel: {
    title: "Publish the ticket panel",
    hint: "In the channel where customers ask for help, type the command below. This step is confirmed when the first ticket arrives through it.",
    command: "/ticket-panel-post",
    to: "/tickets", action: "See tickets",
  },
  team: {
    title: "Invite your team",
    hint: "Staff get their own sign-in and see the tickets, orders and tasks they work on.",
    to: "/invitations", action: "Invite people",
  },
};

const STATE_LABEL: Record<StepStatus["state"], string> = {
  done: "Done",
  todo: "To do",
  locked: "Locked",
  unknown: "Not confirmed",
};

function Mark({ step, index }: { step: StepStatus; index: number }) {
  const content = step.state === "done" ? "✓" : step.state === "locked" ? "–" : String(index + 1);
  return <span className={styles.mark} aria-hidden="true">{content}</span>;
}

function StepAction({ step }: { step: StepStatus }) {
  const text = TEXT[step.key];
  if (step.state === "done") return null;
  if (step.state === "locked") {
    return (
      <span className={styles.note}>
        {tr("First:")} {tr(TEXT[step.waitsFor!].title)}
      </span>
    );
  }
  if (step.needsSomeoneElse) return <span className={styles.note}><T>Ask an owner or admin</T></span>;
  if (step.state === "unknown") return <span className={styles.note}><T>Couldn't check this step</T></span>;
  return (
    <Link to={text.to} className={styles.action}>
      {tr(text.action)} <span className={styles.arrow} aria-hidden="true">→</span>
    </Link>
  );
}

/**
 * "Start here" on the dashboard: the organization's five setup steps, each read from saved data,
 * in order (a step only counts once the ones it builds on are done). Shown to people who can do at
 * least one setup action. When every step is done it folds into one line that can reopen it.
 */
export function GettingStarted({ orgId, user }: { orgId: string; user: Pick<UserProfile, "id" | "status"> }) {
  const [steps, setSteps] = useState<StepStatus[] | null>(null);
  const [reopened, setReopened] = useState(false);
  const { id: userId, status } = user;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const permissions = await loadMyPermissions(orgId, userId);
      if (!canSetUp(permissions)) return;
      const facts = await loadSetupFacts(orgId, { status });
      if (!cancelled) setSteps(computeSteps(facts, permissions));
    })().catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [orgId, userId, status]);

  if (!steps) return null;
  const done = steps.filter((s) => s.state === "done").length;
  const complete = isSetupComplete(steps);

  if (complete && !reopened) {
    return (
      <div className={styles.completeBar}>
        <span className={styles.completeMark} aria-hidden="true">✓</span>
        <span><T>Setup complete</T></span>
        <button type="button" className="ghost" onClick={() => setReopened(true)}>
          <T>Show setup guide</T>
        </button>
      </div>
    );
  }

  return (
    <section className={styles.card} aria-labelledby="getting-started-title">
      <div className={styles.header}>
        <h2 id="getting-started-title"><T>Start here</T></h2>
        <span className={styles.progress}>
          {done} / {steps.length} <T>done</T>
        </span>
      </div>
      <div
        className={styles.bar} role="progressbar" aria-valuemin={0} aria-valuemax={steps.length} aria-valuenow={done}
        aria-label={tr("Setup progress")}
      >
        <div className={styles.barFill} style={{ width: `${(done / steps.length) * 100}%` }} />
      </div>
      <ol className={styles.steps}>
        {steps.map((step, index) => {
          const text = TEXT[step.key];
          return (
            <li key={step.key} className={`${styles.step} ${styles[step.state] ?? ""}`} data-state={step.state}>
              <Mark step={step} index={index} />
              <div>
                <div className={styles.title}>
                  {tr(text.title)}
                  <span className="visually-hidden"> ({tr(STATE_LABEL[step.state])})</span>
                </div>
                {step.state !== "done" && (
                  <div className={styles.hint}>
                    {tr(text.hint)}
                    {text.command && <> <code dir="ltr">{text.command}</code></>}
                  </div>
                )}
              </div>
              <StepAction step={step} />
            </li>
          );
        })}
      </ol>
      {complete && (
        <div className={styles.footer}>
          <button type="button" className="ghost" onClick={() => setReopened(false)}>
            <T>Hide setup guide</T>
          </button>
        </div>
      )}
    </section>
  );
}
