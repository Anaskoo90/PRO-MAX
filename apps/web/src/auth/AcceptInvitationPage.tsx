import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { passwordProblems } from "./formRules";
import { takeTokenFromUrl } from "./urlToken";
import styles from "./LoginPage.module.css";
import { T, tr } from "../i18n/I18n";

function messageOf(err: unknown): string {
  if (err instanceof ApiRequestError) {
    const detail = err.details?.find((d) => d.message)?.message;
    return detail ? `${err.message}: ${detail}` : err.message;
  }
  return "Couldn't accept the invitation. Please try again.";
}

/**
 * /accept-invitation?token=... — the link in an invitation email. The token is taken out of the
 * address bar at once (no history, no Referer leak); the invitee chooses a name and password and
 * joins with exactly the role they were invited with.
 */
export function AcceptInvitationPage() {
  const [token] = useState(() => takeTokenFromUrl());
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [joinedEmail, setJoinedEmail] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  const problems = password ? passwordProblems(password) : [];

  async function handleSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    if (problems.length > 0) {
      setError(`Your password needs ${problems.join(", ")}.`);
      return;
    }
    if (password !== confirmPassword) {
      setError("The passwords don't match.");
      return;
    }
    setIsBusy(true);
    try {
      const profile = await api.auth.acceptInvitation(token, password, displayName.trim());
      setJoinedEmail(profile.email);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setIsBusy(false);
    }
  }

  if (!token) {
    return (
      <div className={styles.page}>
        <div className={styles.card}>
          <h1><T>Invitation link missing</T></h1>
          <p><T>Open the link from your invitation email again, or ask for a new invitation.</T></p>
          <Link to="/login"><T>Go to sign in</T></Link>
        </div>
      </div>
    );
  }

  if (joinedEmail) {
    return (
      <div className={styles.page}>
        <div className={styles.card} role="status">
          <h1><T>You're in</T></h1>
          <p>
            <T>Your account</T> <strong>{joinedEmail}</strong> is ready. Sign in with your organization's sign-in name and your
            new password.
          </p>
          <Link to="/login" state={{ email: joinedEmail }}>
            <T>Go to sign in</T>
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <form className={styles.card} onSubmit={(event) => void handleSubmit(event)}>
        <h1><T>Join your team on GuildDesk</T></h1>
        <label className={styles.field}>
          <T>Your name</T>
          <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} maxLength={200} required />
        </label>
        <label className={styles.field}>
          <T>Password</T>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" required />
        </label>
        {problems.length > 0 && <p className={styles.hint}>Still needed: {problems.join(", ")}.</p>}
        <label className={styles.field}>
          <T>Confirm password</T>
          <input
            type="password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            autoComplete="new-password"
            required
          />
        </label>
        {error && <p className={styles.error}>{error}</p>}
        <button type="submit" aria-busy={isBusy || undefined} disabled={isBusy}>
          {isBusy ? tr("Joining…") : tr("Accept invitation")}
        </button>
      </form>
    </div>
  );
}
