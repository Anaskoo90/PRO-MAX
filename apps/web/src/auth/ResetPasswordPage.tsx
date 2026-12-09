import { useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { prefillFromState, takeTokenFromUrl } from "./urlToken";
import styles from "./LoginPage.module.css";

function messageOf(err: unknown, fallback: string): string {
  if (err instanceof ApiRequestError) {
    const detail = err.details?.find((d) => d.message)?.message;
    return detail ? `${err.message}: ${detail}` : err.message;
  }
  return fallback;
}

/**
 * /reset-password: without a token, asks for a reset link (organization + email); with the
 * token from the emailed link (/reset-password?token=...), sets the new password.
 */
export function ResetPasswordPage() {
  const location = useLocation();
  const prefill = prefillFromState(location.state);
  const [token] = useState(() => takeTokenFromUrl());
  const [orgSlug, setOrgSlug] = useState(prefill.orgSlug);
  const [email, setEmail] = useState(prefill.email);
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [isBusy, setIsBusy] = useState(false);

  async function handleRequest(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    setIsBusy(true);
    try {
      await api.auth.requestPasswordReset(orgSlug.trim(), email.trim());
      setDone(true);
    } catch (err) {
      setError(messageOf(err, "Couldn't send a reset link. Please try again."));
    } finally {
      setIsBusy(false);
    }
  }

  async function handleReset(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    if (newPassword !== confirmPassword) {
      setError("The new passwords don't match.");
      return;
    }
    setIsBusy(true);
    try {
      await api.auth.resetPassword(token, newPassword);
      setDone(true);
    } catch (err) {
      setError(messageOf(err, "Couldn't reset the password. Please try again."));
    } finally {
      setIsBusy(false);
    }
  }

  if (token) {
    return (
      <div className={styles.page}>
        <form className={styles.card} onSubmit={(event) => void handleReset(event)}>
          <h1>Choose a new password</h1>
          {done ? (
            <>
              <p role="status">Your password has been reset and every device was signed out. Sign in with your new password.</p>
              <Link to="/login">Go to sign in</Link>
            </>
          ) : (
            <>
              <label className={styles.field}>
                New password
                <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" required />
              </label>
              <label className={styles.field}>
                Confirm new password
                <input type="password" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} autoComplete="new-password" required />
              </label>
              {error && <p className={styles.error}>{error}</p>}
              <button type="submit" disabled={isBusy}>
                {isBusy ? "Saving…" : "Set new password"}
              </button>
              <p className={styles.hint}>
                Link expired? <Link to="/reset-password" reloadDocument>Ask for a new one</Link>.
              </p>
            </>
          )}
        </form>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <form className={styles.card} onSubmit={(event) => void handleRequest(event)}>
        <h1>Reset your password</h1>
        <label className={styles.field}>
          Organization
          <input value={orgSlug} onChange={(event) => setOrgSlug(event.target.value)} placeholder="acme" required />
        </label>
        <label className={styles.field}>
          Email
          <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        </label>
        {error && <p className={styles.error}>{error}</p>}
        {done && (
          <p role="status">
            If an account with that email exists in that organization, a reset link is on its way. Check your inbox.
          </p>
        )}
        <button type="submit" disabled={isBusy}>
          {isBusy ? "Sending…" : "Send reset link"}
        </button>
        <p className={styles.hint}>
          <Link to="/login">Back to sign in</Link>
        </p>
      </form>
    </div>
  );
}
