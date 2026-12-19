import { useState, type FormEvent } from "react";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState } from "../components/AsyncState";
import { T, dateLocale, tr } from "../i18n/I18n";
import styles from "../pages/Work.module.css";
import { errorMessage, memberName, useLoad, useOrgMembers } from "./workUtils";

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

/** " (Europe/London)" when a shift was set on another clock than this browser's; else "". */
function zoneNote(timezone: string | undefined): string {
  return timezone && timezone !== TZ ? ` (${timezone})` : "";
}

/** The team's weekly shifts, who is on now, and leave requests. */
export function SchedulePage() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const members = useOrgMembers(orgId);
  const { value: myRoles } = useLoad(() => api.roles.listForMember(orgId, user?.id ?? ""), [orgId, user?.id], "");
  const isManager = !!myRoles?.some((r) => r.name === "org_owner" || r.name === "org_admin");
  const { value, error, reload } = useLoad(
    async () => {
      const [shifts, onNow, leave, autoAssign] = await Promise.all([
        api.work.listShifts(orgId),
        api.work.onNow(orgId, TZ),
        api.work.listLeave(orgId),
        api.work.getAutoAssign(orgId).catch(() => ({ enabled: false })),
      ]);
      return { shifts, onNow, leave, autoAssign: autoAssign.enabled };
    },
    [orgId],
    "Failed to load the schedule.",
  );
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [shiftUser, setShiftUser] = useState("");
  const [weekday, setWeekday] = useState(0);
  const [start, setStart] = useState("09:00");
  const [end, setEnd] = useState("17:00");
  const [leaveFrom, setLeaveFrom] = useState("");
  const [leaveTo, setLeaveTo] = useState("");
  const [reason, setReason] = useState("");
  const [lastRun, setLastRun] = useState<string | null>(null);

  async function run(action: () => Promise<unknown>, fallback: string) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reload();
    } catch (err) {
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  if (error) return <ErrorState message={error} onRetry={reload} />;
  const shifts = value?.shifts ?? [];
  const staff = [...new Set(shifts.map((s) => s.user_id))];
  const name = (id: string) => memberName(members, id);
  const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString(dateLocale());

  function addShift(event: FormEvent) {
    event.preventDefault();
    if (!shiftUser) return;
    void run(() => api.work.addShift(orgId, { user_id: shiftUser, weekday, start_time: start, end_time: end, timezone: TZ }), "Could not add the shift.");
  }

  function requestLeave(event: FormEvent) {
    event.preventDefault();
    if (!leaveFrom || !leaveTo) return;
    void run(async () => {
      await api.work.requestLeave(orgId, { start_date: leaveFrom, end_date: leaveTo, reason: reason.trim() }, TZ);
      setReason("");
    }, "Could not send the request.");
  }

  return (
    <div>
      <div className={styles.header}>
        <h1>
          <T>Schedule</T>
        </h1>
        <span className={styles.muted}>
          {tr("Times are in your time zone")}: {TZ}
        </span>
      </div>
      {actionError && <ErrorState message={actionError} />}

      <section className={styles.section} aria-label={tr("Hand over and share out tickets")}>
        <h2><T>Hand over and share out tickets</T></h2>
        <p className={styles.muted}>
          <T>When it's on, every minute: tickets held by someone whose shift has ended go to someone on shift, and tickets nobody has claimed are shared out. Each goes to whoever on shift holds the fewest. Only members who linked their Discord account receive tickets; people with no shifts in the schedule keep theirs.</T>
        </p>
        <label>
          <input
            type="checkbox"
            checked={value?.autoAssign ?? false}
            disabled={!isManager || busy}
            onChange={(e) => void run(() => api.work.setAutoAssign(orgId, e.target.checked), "Could not change this setting.")}
          />{" "}
          <T>Hand over and share out tickets by shift</T>
        </label>
        {isManager && value?.autoAssign && (
          <p>
            <button type="button" className={styles.secondary} disabled={busy}
              onClick={() => void run(async () => {
                const moves = await api.work.runAutoAssign(orgId);
                setLastRun(moves.length === 0 ? tr("Nothing to move right now.")
                  : moves.map((m) => `#${m.ticket_number} → ${name(m.to_user_id)}`).join(", "));
              }, "Could not share out tickets.")}>
              <T>Do it now</T>
            </button>{" "}
            {lastRun && <span role="status">{lastRun}</span>}
          </p>
        )}
      </section>

      <section className={styles.section} aria-label="On now">
        <h2>
          <T>On now</T>
        </h2>
        {value && value.onNow.length === 0 ? (
          <p className={styles.muted}>
            <T>Nobody is on shift right now.</T>
          </p>
        ) : (
          <ul className={styles.list}>
            {value?.onNow.map((s) => (
              <li key={s.id}>
                <span>{name(s.user_id)}</span>
                <span className={styles.muted}>
                  {s.start_time}–{s.end_time}
                  {zoneNote(s.timezone)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className={styles.section} aria-label="Weekly shifts">
        <h2>
          <T>Weekly shifts</T>
        </h2>
        {staff.length === 0 ? (
          <p className={styles.muted}>
            <T>No shifts yet.</T>
          </p>
        ) : (
          <table className={styles.table} aria-label="Shift table">
            <thead>
              <tr>
                <th>
                  <T>Member</T>
                </th>
                {WEEKDAYS.map((d) => (
                  <th key={d}>{tr(d)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {staff.map((userId) => (
                <tr key={userId}>
                  <td>{name(userId)}</td>
                  {WEEKDAYS.map((d, i) => (
                    <td key={d}>
                      {shifts
                        .filter((s) => s.user_id === userId && s.weekday === i)
                        .map((s) => (
                          <div key={s.id}>
                            {s.start_time}–{s.end_time}
                            {zoneNote(s.timezone)}
                            {isManager && (
                              <button
                                type="button"
                                className={styles.linkButton}
                                aria-label={`Remove shift ${name(userId)} ${d} ${s.start_time}`}
                                disabled={busy}
                                onClick={() => void run(() => api.work.deleteShift(orgId, s.id), "Could not remove the shift.")}
                              >
                                ×
                              </button>
                            )}
                          </div>
                        ))}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {isManager && (
          <form className={styles.form} aria-label="Add shift" onSubmit={addShift}>
            <label>
              <T>Member</T>
              <select aria-label="Shift member" value={shiftUser} onChange={(e) => setShiftUser(e.target.value)}>
                <option value="">{tr("Choose a member…")}</option>
                {members.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.display_name || m.email}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <T>Day</T>
              <select aria-label="Shift day" value={weekday} onChange={(e) => setWeekday(Number(e.target.value))}>
                {WEEKDAYS.map((d, i) => (
                  <option key={d} value={i}>
                    {tr(d)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <T>From</T>
              <input aria-label="Shift start" type="time" value={start} onChange={(e) => setStart(e.target.value)} />
            </label>
            <label>
              <T>To</T>
              <input aria-label="Shift end" type="time" value={end} onChange={(e) => setEnd(e.target.value)} />
            </label>
            <button type="submit" aria-busy={busy || undefined} disabled={busy || !shiftUser || end <= start}>
              <T>Add shift</T>
            </button>
          </form>
        )}
      </section>

      <section className={styles.section} aria-label="Leave">
        <h2>
          <T>Leave</T>
        </h2>
        <form className={styles.form} aria-label="Request leave" onSubmit={requestLeave}>
          <label>
            <T>From</T>
            <input aria-label="Leave from" type="date" value={leaveFrom} onChange={(e) => setLeaveFrom(e.target.value)} />
          </label>
          <label>
            <T>To</T>
            <input aria-label="Leave to" type="date" value={leaveTo} onChange={(e) => setLeaveTo(e.target.value)} />
          </label>
          <label>
            <T>Reason</T>
            <input aria-label="Leave reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
          </label>
          <button type="submit" aria-busy={busy || undefined} disabled={busy || !leaveFrom || !leaveTo || leaveTo < leaveFrom}>
            <T>Request leave</T>
          </button>
        </form>
        {value && value.leave.length === 0 && (
          <p className={styles.muted}>
            <T>No leave requests.</T>
          </p>
        )}
        <ul className={styles.list} aria-label="Leave requests">
          {value?.leave.map((l) => (
            <li key={l.id} aria-label={`Leave of ${name(l.user_id)}`}>
              <span>
                <strong>{name(l.user_id)}</strong> · {day(l.start_date)} → {day(l.end_date)}
                {l.reason ? ` · ${l.reason}` : ""}
              </span>
              <span>
                <span className={styles.badge}>{tr(`leave_${l.status}`)}</span>{" "}
                {isManager && l.status === "pending" && l.user_id !== user?.id && (
                  <>
                    <button
                      type="button"
                      className={styles.button}
                      disabled={busy}
                      onClick={() => void run(() => api.work.decideLeave(orgId, l.id, true), "Could not approve.")}
                    >
                      <T>Approve</T>
                    </button>{" "}
                    <button
                      type="button"
                      className={`danger ${styles.secondary}`}
                      disabled={busy}
                      onClick={() => void run(() => api.work.decideLeave(orgId, l.id, false), "Could not reject.")}
                    >
                      <T>Reject</T>
                    </button>
                  </>
                )}
                {l.user_id === user?.id && (l.status === "pending" || l.status === "approved") && (
                  <button
                    type="button"
                    className={styles.secondary}
                    disabled={busy}
                    onClick={() => void run(() => api.work.cancelLeave(orgId, l.id, TZ), "Could not cancel.")}
                  >
                    <T>Cancel request</T>
                  </button>
                )}
              </span>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
