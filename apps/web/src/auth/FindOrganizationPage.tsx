import { useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { prefillFromState } from "./urlToken";
import styles from "./LoginPage.module.css";
import { T, tr } from "../i18n/I18n";

/**
 * "Forgot your organization?": the organizations an address can sign in to are emailed to that
 * address. The page shows the same message whether or not any exist, so it reveals nothing.
 */
export function FindOrganizationPage() {
  const location = useLocation();
  const [email, setEmail] = useState(prefillFromState(location.state).email);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  async function handleSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    setIsBusy(true);
    try {
      await api.auth.findMyOrganizations(email.trim());
      setSent(true);
    } catch (err) {
      setError(err instanceof ApiRequestError ? err.message : "Couldn't send the email. Please try again.");
    } finally {
      setIsBusy(false);
    }
  }

  return (
    <div className={styles.page}>
      <form className={styles.card} onSubmit={(event) => void handleSubmit(event)}>
        <h1><T>Find your organization</T></h1>
        <p className={styles.hint}>
          We'll email you the organizations this address can sign in to, with the name to enter on the
          sign-in page.
        </p>
        <label className={styles.field}>
          <T>Email</T>
          <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        </label>
        {error && <p className={styles.error}>{error}</p>}
        {sent && (
          <p role="status">
            <T>If this address has a GuildDesk account, we've sent it the list of its organizations. Check your inbox.</T>
          </p>
        )}
        <button type="submit" aria-busy={isBusy || undefined} disabled={isBusy}>
          {isBusy ? tr("Sending…") : tr("Email me my organizations")}
        </button>
        <p className={styles.hint}>
          <Link to="/login"><T>Back to sign in</T></Link>
        </p>
      </form>
    </div>
  );
}
