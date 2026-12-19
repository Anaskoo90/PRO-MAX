import { useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { useAuth } from "./AuthContext";
import { returnPathFromState } from "./returnPath";
import styles from "./LoginPage.module.css";
import { T, tr } from "../i18n/I18n";

type Step = { kind: "credentials" } | { kind: "mfa"; challengeToken: string };

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiRequestError ? err.message : fallback;
}

export function LoginPage() {
  const { login, completeMfaChallenge } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const returnTo = returnPathFromState(location.state);

  const [step, setStep] = useState<Step>({ kind: "credentials" });
  const [orgSlug, setOrgSlug] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleCredentialsSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    setIsSubmitting(true);
    try {
      const outcome = await login(orgSlug.trim(), email.trim(), password);
      if (outcome.requiresMfa && outcome.mfaChallengeToken) {
        setStep({ kind: "mfa", challengeToken: outcome.mfaChallengeToken });
      } else {
        navigate(returnTo, { replace: true });
      }
    } catch (err) {
      setError(errorMessage(err, "Unable to sign in. Please check your details and try again."));
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleMfaSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (step.kind !== "mfa") return;
    setError(null);
    setIsSubmitting(true);
    try {
      await completeMfaChallenge(step.challengeToken, code.trim());
      navigate(returnTo, { replace: true });
    } catch (err) {
      setError(errorMessage(err, "That code didn't work. Please try again."));
    } finally {
      setIsSubmitting(false);
    }
  }

  if (step.kind === "mfa") {
    return (
      <div className={styles.page}>
        <form className={styles.card} onSubmit={handleMfaSubmit}>
          <h1><T>Verify your identity</T></h1>
          <p className={styles.hint}><T>Enter the 6-digit code from your authenticator app.</T></p>
          <label className={styles.field}>
            <T>Verification code</T>
            <input
              value={code}
              onChange={(event) => setCode(event.target.value)}
              inputMode="numeric"
              autoComplete="one-time-code"
              autoFocus
              required
            />
          </label>
          {error && <p className={styles.error}>{error}</p>}
          <button type="submit" aria-busy={isSubmitting || undefined} disabled={isSubmitting}>
            {isSubmitting ? tr("Verifying…") : tr("Verify")}
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <form className={styles.card} onSubmit={handleCredentialsSubmit}>
        <h1><T>Sign in to GuildDesk</T></h1>
        <label className={styles.field}>
          <T>Organization</T>
          <input
            value={orgSlug}
            onChange={(event) => setOrgSlug(event.target.value)}
            placeholder="acme"
            autoComplete="organization"
            required
          />
        </label>
        <p className={styles.hint}>
          Your organization's slug.{" "}
          <Link to="/find-organization" state={{ email: email.trim() }}>
            <T>Forgot your organization?</T>
          </Link>
        </p>
        <label className={styles.field}>
          <T>Email</T>
          <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        </label>
        <label className={styles.field}>
          <T>Password</T>
          <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} required />
        </label>
        {error && <p className={styles.error}>{error}</p>}
        {error?.includes("pending_verification") && (
          <p className={styles.hint}>
            Your email address isn't verified yet.{" "}
            <Link to="/verify-email" state={{ orgSlug: orgSlug.trim(), email: email.trim() }}>
              <T>Send a new verification link</T>
            </Link>
          </p>
        )}
        <button type="submit" aria-busy={isSubmitting || undefined} disabled={isSubmitting}>
          {isSubmitting ? tr("Signing in…") : tr("Sign in")}
        </button>
        <div className={styles.links}>
          <Link to="/signup"><T>Create an organization</T></Link>
          <Link to="/reset-password" state={{ orgSlug: orgSlug.trim(), email: email.trim() }}>
            <T>Forgot your password?</T>
          </Link>
          <Link to="/verify-email" state={{ orgSlug: orgSlug.trim(), email: email.trim() }}>
            <T>Didn't get the verification email?</T>
          </Link>
          <Link to="/privacy"><T>Privacy</T></Link>
        </div>
      </form>
    </div>
  );
}
