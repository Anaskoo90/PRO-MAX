import { useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { prefillFromState, takeTokenFromUrl } from "./urlToken";
import styles from "./LoginPage.module.css";
import { T, tr } from "../i18n/I18n";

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
          <h1><T>Choose a new password</T></h1>
          {done ? (
            <>
              <p role="status"><T>Your password has been reset and every device was signed out. Sign in with your new password.</T></p>
              <Link to="/login"><T>Go to sign in</T></Link>
            </>
          ) : (
            <>
              <label className={styles.field}>
                <T>New password</T>
                <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" required />
              </label>
              <label className={styles.field}>
                <T>Confirm new password</T>
                <input type="password" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} autoComplete="new-password" required />
              </label>
              {error && <p className={styles.error}>{error}</p>}
              <button type="submit" aria-busy={isBusy || undefined} disabled={isBusy}>
                {isBusy ? tr("Saving…") : tr("Set new password")}
              </button>
              <p className={styles.hint}>
                <T>Link expired?</T> <Link to="/reset-password" reloadDocument><T>Ask for a new one</T></Link>.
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
        <h1><T>Reset your password</T></h1>
        <label className={styles.field}>
          <T>Organization</T>
          <input value={orgSlug} onChange={(event) => setOrgSlug(event.target.value)} placeholder="acme" required />
        </label>
        <label className={styles.field}>
          <T>Email</T>
          <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        </label>
        {error && <p className={styles.error}>{error}</p>}
        {done && (
          <p role="status">
            <T>If an account with that email exists in that organization, a reset link is on its way. Check your inbox.</T>
          </p>
        )}
        <button type="submit" aria-busy={isBusy || undefined} disabled={isBusy}>
          {isBusy ? tr("Sending…") : tr("Send reset link")}
        </button>
        <p className={styles.hint}>
          <Link to="/login"><T>Back to sign in</T></Link>
        </p>
      </form>
    </div>
  );
}
