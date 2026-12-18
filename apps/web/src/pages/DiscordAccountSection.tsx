import { useEffect, useState } from "react";
import { ApiRequestError, type MemberLink, type MemberLinkCode } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState } from "../components/AsyncState";
import { T, dateLocale, tr } from "../i18n/I18n";
import styles from "./SettingsPage.module.css";

function message(error: unknown, fallback: string): string {
  return error instanceof ApiRequestError ? error.message : tr(fallback);
}

/**
 * Account settings: link your Discord account, so tickets you handle in Discord and the orders and
 * commissions recorded here count for the same person.
 */
export function DiscordAccountSection() {
  const { user } = useAuth();
  const orgId = user?.org_id ?? "";
  const [link, setLink] = useState<MemberLink | null | undefined>(undefined);
  const [discordName, setDiscordName] = useState<string | null>(null);
  const [code, setCode] = useState<MemberLinkCode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    if (!orgId || !user) return;
    try {
      const links = await api.discord.listMemberLinks(orgId);
      const mine = links.find((l) => l.user_id === user.id) ?? null;
      setLink(mine);
      if (mine) {
        const names = await api.ticketDetail.discordNames(orgId, [mine.discord_user_id]).catch(() => ({}));
        setDiscordName((names as Record<string, string>)[mine.discord_user_id] ?? null);
      }
    } catch (err) {
      setError(message(err, "Couldn't load your Discord link."));
      setLink(null);
    }
  }

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orgId, user?.id]);

  async function getCode() {
    setBusy(true);
    setError(null);
    try {
      setCode(await api.discord.requestMemberLinkCode(orgId));
    } catch (err) {
      setError(message(err, "Couldn't create a code."));
    } finally {
      setBusy(false);
    }
  }

  async function unlink() {
    if (!user) return;
    setBusy(true);
    setError(null);
    try {
      await api.discord.unlinkMember(orgId, user.id);
      setCode(null);
      await load();
    } catch (err) {
      setError(message(err, "Couldn't unlink your Discord account."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className={styles.securitySection} aria-labelledby="account-discord">
      <h2 id="account-discord"><T>Discord account</T></h2>
      <p className={styles.hint}>
        <T>Link it so the tickets you handle in Discord, and the orders and commissions here, count for you.</T>
      </p>
      {link === undefined ? null : link ? (
        <>
          <p className={styles.readOnlyRow}>
            <T>Linked to</T> <strong>{discordName ?? `${tr("Discord user")} ${link.discord_user_id}`}</strong>{" "}
            ({new Date(link.linked_at).toLocaleDateString(dateLocale())})
          </p>
          <button type="button" className="danger" aria-busy={busy || undefined} disabled={busy} onClick={() => void unlink()}>
            <T>Unlink Discord account</T>
          </button>
        </>
      ) : (
        <>
          <p className={styles.readOnlyRow}><T>Not linked yet.</T></p>
          {code ? (
            <div className={styles.readOnlyRow}>
              <T>In your organization's Discord server, type:</T>
              <pre dir="ltr" aria-label={tr("Command to type in Discord")}>{code.command}</pre>
              <T>The code works once and expires at</T>{" "}
              {new Date(code.expires_at).toLocaleTimeString(dateLocale(), { hour: "2-digit", minute: "2-digit" })}.{" "}
              <button type="button" className="ghost" onClick={() => void load()}>
                <T>I've done it, check again</T>
              </button>
            </div>
          ) : (
            <button type="button" className="primary" aria-busy={busy || undefined} disabled={busy} onClick={() => void getCode()}>
              <T>Link Discord account</T>
            </button>
          )}
        </>
      )}
      {error && <ErrorState message={error} />}
    </section>
  );
}
