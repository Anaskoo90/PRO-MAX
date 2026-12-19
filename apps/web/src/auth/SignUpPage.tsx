import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ApiRequestError, type RegisteredOrganization } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { isValidSlug, passwordProblems, suggestSlug } from "./formRules";
import styles from "./LoginPage.module.css";
import { T, tr } from "../i18n/I18n";

function messageOf(err: unknown): string {
  if (err instanceof ApiRequestError) {
    if (err.status === 429) return "Too many sign-up attempts. Please wait and try again later.";
    const detail = err.details?.find((d) => d.message)?.message;
    return detail ? `${err.message}: ${detail}` : err.message;
  }
  return "Couldn't create your organization. Please try again.";
}

/**
 * /signup — self-service: creates an organization and its owner account. The owner verifies their
 * email (link sent by the API) before signing in.
 */
export function SignUpPage() {
  const [orgName, setOrgName] = useState("");
  const [slug, setSlug] = useState("");
  const [slugEdited, setSlugEdited] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<RegisteredOrganization | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  const problems = password ? passwordProblems(password) : [];

  function handleOrgName(value: string): void {
    setOrgName(value);
    if (!slugEdited) setSlug(suggestSlug(value));
  }

  async function handleSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    if (!isValidSlug(slug)) {
      setError("The sign-in name must be 3–50 lower-case letters, digits or hyphens, starting and ending with a letter or digit.");
      return;
    }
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
      setCreated(
        await api.auth.registerOrganization({
          orgName: orgName.trim(),
          slug,
          ownerEmail: email.trim(),
          ownerPassword: password,
          ownerDisplayName: displayName.trim(),
        }),
      );
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setIsBusy(false);
    }
  }

  if (created) {
    return (
      <div className={styles.page}>
        <div className={styles.card} role="status">
          <h1><T>Check your email</T></h1>
          <p>
            <strong>{created.name}</strong> <T>is ready. We sent a verification link to</T> <strong>{email.trim()}</strong>.
            Open it, then sign in with the organization name <strong>{created.slug}</strong>.
          </p>
          <Link to="/login" state={{ orgSlug: created.slug, email: email.trim() }}>
            <T>Go to sign in</T>
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <form className={styles.card} onSubmit={(event) => void handleSubmit(event)}>
        <h1><T>Create your organization</T></h1>
        <label className={styles.field}>
          <T>Organization name</T>
          <input value={orgName} onChange={(e) => handleOrgName(e.target.value)} maxLength={200} required />
        </label>
        <label className={styles.field}>
          <T>Sign-in name</T>
          <input
            value={slug}
            onChange={(e) => {
              setSlugEdited(true);
              setSlug(e.target.value.toLowerCase());
            }}
            placeholder="acme"
            maxLength={50}
            required
          />
        </label>
        <p className={styles.hint}><T>Members type this when they sign in.</T></p>
        <label className={styles.field}>
          <T>Your name</T>
          <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} maxLength={200} required />
        </label>
        <label className={styles.field}>
          <T>Email</T>
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required />
        </label>
        <label className={styles.field}>
          <T>Password</T>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            required
          />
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
          {isBusy ? tr("Creating…") : tr("Create organization")}
        </button>
        <p className={styles.hint}>
          <T>Already have an account?</T> <Link to="/login"><T>Sign in</T></Link>
          {" · "}<Link to="/privacy"><T>What we keep (privacy)</T></Link>
        </p>
      </form>
    </div>
  );
}
