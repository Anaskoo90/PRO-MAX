import { useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { prefillFromState, takeTokenFromUrl } from "./urlToken";
import styles from "./LoginPage.module.css";
import { T, tr } from "../i18n/I18n";

function messageOf(err: unknown, fallback: string): string {
  return err instanceof ApiRequestError ? err.message : fallback;
}

/**
 * Target of the verification email (/verify-email?token=...). Verifying needs a click, so a
 * mail scanner that opens the link cannot use the token up. Without a token (or after a
 * failure) it offers a new link: login is refused until the address is verified, so this
 * page is the only way back in for someone whose first email was lost.
 */
export function VerifyEmailPage() {
  const location = useLocation();
  const prefill = prefillFromState(location.state);
  const [token] = useState(() => takeTokenFromUrl());
  const [verified, setVerified] = useState(false);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [orgSlug, setOrgSlug] = useState(prefill.orgSlug);
  const [email, setEmail] = useState(prefill.email);
  const [sent, setSent] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  async function handleVerify(): Promise<void> {
    setVerifyError(null);
    setIsBusy(true);
    try {
      await api.auth.verifyEmail(token);
      setVerified(true);
    } catch (err) {
      setVerifyError(messageOf(err, "This link didn't work. Ask for a new one below."));
    } finally {
      setIsBusy(false);
    }
  }

  async function handleResend(event: FormEvent): Promise<void> {
    event.preventDefault();
    setSendError(null);
    setIsBusy(true);
    try {
      await api.auth.requestVerificationEmail(orgSlug.trim(), email.trim());
      setSent(true);
    } catch (err) {
      setSendError(messageOf(err, "Couldn't send a new link. Please try again."));
    } finally {
      setIsBusy(false);
    }
  }

  if (verified) {
    return (
      <div className={styles.page}>
        <div className={styles.card}>
          <h1><T>Email verified</T></h1>
          <p role="status"><T>Your email address is verified. You can sign in now.</T></p>
          <Link to="/login"><T>Go to sign in</T></Link>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <div className={styles.card}>
        <h1><T>Verify your email address</T></h1>
        {token && !verifyError && (
          <>
            <p className={styles.hint}><T>Confirm that this is your email address to finish setting up your account.</T></p>
            <button type="button" className={styles.primary} onClick={() => void handleVerify()} disabled={isBusy}>
              {isBusy ? tr("Verifying…") : tr("Verify my email")}
            </button>
          </>
        )}
        {verifyError && <p className={styles.error}>{verifyError}</p>}
        {(!token || verifyError) && (
          <form onSubmit={(event) => void handleResend(event)}>
            <p className={styles.hint}><T>Get a new verification link.</T></p>
            <label className={styles.field}>
              <T>Organization</T>
              <input value={orgSlug} onChange={(event) => setOrgSlug(event.target.value)} placeholder="acme" required />
            </label>
            <label className={styles.field}>
              <T>Email</T>
              <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
            </label>
            {sendError && <p className={styles.error}>{sendError}</p>}
            {sent && (
              <p role="status">
                If an account with that email is waiting for verification in that organization, a new link is on its
                way. Check your inbox.
              </p>
            )}
            <button type="submit" aria-busy={isBusy || undefined} disabled={isBusy}>
              {isBusy ? tr("Sending…") : tr("Send verification link")}
            </button>
          </form>
        )}
        <p className={styles.hint}>
          <Link to="/login"><T>Back to sign in</T></Link>
        </p>
      </div>
    </div>
  );
}
