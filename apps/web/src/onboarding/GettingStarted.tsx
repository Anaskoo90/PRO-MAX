import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/apiClient";
import { T, tr } from "../i18n/I18n";
import styles from "./GettingStarted.module.css";

/** What a new store has set up so far; each flag is read from the real data, never stored. */
export interface SetupProgress {
  discordLinked: boolean;
  categoryCreated: boolean;
  firstTicket: boolean;
  teamInvited: boolean;
  shiftsAdded: boolean;
}

interface Step {
  key: keyof SetupProgress;
  title: string;
  hint: string;
  command?: string;
  to: string;
  action: string;
}

const STEPS: Step[] = [
  {
    key: "discordLinked", title: "Link your Discord server", to: "/discord", action: "Open Discord setup",
    hint: "Add the GuildDesk bot to your server, then enter the setup code there with",
    command: "/guilddesk-setup",
  },
  {
    key: "categoryCreated", title: "Create a ticket category", to: "/discord", action: "Add a category",
    hint: "For example \"Support\" or \"Orders\": choose the Discord category for ticket channels and the staff role.",
  },
  {
    key: "firstTicket", title: "Post the ticket panel and open a test ticket", to: "/tickets", action: "See tickets",
    hint: "In the channel where customers should ask for help, type",
    command: "/ticket-panel-post",
  },
  {
    key: "teamInvited", title: "Invite your team", to: "/invitations", action: "Invite people",
    hint: "Staff get their own sign-in and see the tickets, orders and tasks they work on.",
  },
  {
    key: "shiftsAdded", title: "Set who works when", to: "/schedule", action: "Add shifts",
    hint: "Then anyone on your team can see who is on shift with",
    command: "/on-now",
  },
];

const dismissedKey = (orgId: string) => `guilddesk.gettingStarted.hidden.${orgId}`;

function readHidden(orgId: string): boolean {
  try {
    return window.localStorage.getItem(dismissedKey(orgId)) === "1";
  } catch {
    return false;
  }
}

/** Reads each step's state from the existing APIs. A step whose data can't be read counts as not done. */
export async function loadSetupProgress(orgId: string): Promise<SetupProgress> {
  const ok = <T,>(promise: Promise<T>) => promise.catch(() => null);
  const [links, tickets, members, invitations, shifts] = await Promise.all([
    ok(api.discord.listGuildLinks(orgId)),
    ok(api.tickets.search(orgId, { page_size: 1 })),
    ok(api.organizations.searchMembers(orgId, { page_size: 1 })),
    ok(api.invitations.listPending(orgId)),
    ok(api.work.listShifts(orgId)),
  ]);
  const active = (links ?? []).filter((link) => link.status === "active" && !link.revoked_at);
  const categoryLists = await Promise.all(
    active.map((link) => ok(api.ticketCategories.listForGuild(orgId, link.discord_guild_id, false))),
  );
  return {
    discordLinked: active.length > 0,
    categoryCreated: categoryLists.some((list) => (list ?? []).length > 0),
    firstTicket: (tickets?.total ?? 0) > 0,
    teamInvited: (members?.total ?? 0) > 1 || (invitations ?? []).length > 0,
    shiftsAdded: (shifts ?? []).length > 0,
  };
}

/**
 * "Start here" for a new store, on the dashboard: the five things to set up, each ticked off from
 * the real data, with a link to where it's done. Shown to owners and admins until everything is
 * done or they hide it (remembered per organization in this browser).
 */
export function GettingStarted({ orgId }: { orgId: string }) {
  const [progress, setProgress] = useState<SetupProgress | null>(null);
  const [hidden, setHidden] = useState(() => readHidden(orgId));

  useEffect(() => {
    if (hidden) return;
    let cancelled = false;
    loadSetupProgress(orgId)
      .then((result) => {
        if (!cancelled) setProgress(result);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [orgId, hidden]);

  if (hidden || !progress) return null;
  const done = STEPS.filter((step) => progress[step.key]).length;
  if (done === STEPS.length) return null;

  function hide() {
    try {
      window.localStorage.setItem(dismissedKey(orgId), "1");
    } catch {
      // Private mode: it just comes back next time.
    }
    setHidden(true);
  }

  return (
    <section className={styles.card} aria-labelledby="getting-started-title">
      <div className={styles.header}>
        <h2 id="getting-started-title"><T>Start here</T></h2>
        <span className={styles.progress}>
          {done} / {STEPS.length} <T>done</T>
        </span>
      </div>
      <div
        className={styles.bar} role="progressbar" aria-valuemin={0} aria-valuemax={STEPS.length} aria-valuenow={done}
        aria-label={tr("Setup progress")}
      >
        <div className={styles.barFill} style={{ width: `${(done / STEPS.length) * 100}%` }} />
      </div>
      <ol className={styles.steps}>
        {STEPS.map((step, index) => {
          const isDone = progress[step.key];
          return (
            <li key={step.key} className={`${styles.step} ${isDone ? styles.done : ""}`}>
              <span className={styles.mark} aria-hidden="true">{isDone ? "✓" : index + 1}</span>
              <div>
                <div className={styles.title}>
                  {tr(step.title)}
                  <span className="visually-hidden">{isDone ? ` (${tr("done")})` : ""}</span>
                </div>
                <div className={styles.hint}>
                  {tr(step.hint)}
                  {step.command && <> <code dir="ltr">{step.command}</code></>}
                </div>
              </div>
              {!isDone && (
                <Link to={step.to} className={styles.action}>
                  {tr(step.action)} <span className={styles.arrow} aria-hidden="true">→</span>
                </Link>
              )}
            </li>
          );
        })}
      </ol>
      <div className={styles.footer}>
        <button type="button" className="ghost" onClick={hide}>
          <T>Hide this list</T>
        </button>
      </div>
    </section>
  );
}
