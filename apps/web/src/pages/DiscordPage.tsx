import { useEffect, useState, type FormEvent } from "react";
import {
  ApiRequestError,
  type DiscordGuildLink,
  type DiscordSetupCode,
  type TicketCategory,
} from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import styles from "./DiscordPage.module.css";
import { T, dateLocale, tr } from "../i18n/I18n";

function messageOf(err: unknown, fallback: string): string {
  if (err instanceof ApiRequestError) {
    if (err.status === 403) return "You don't have permission to manage the Discord integration.";
    return err.message;
  }
  return fallback;
}

function CategoryRow({
  orgId,
  category,
  onChanged,
}: {
  orgId: string;
  category: TicketCategory;
  onChanged: (updated: TicketCategory) => void;
}) {
  const [isEditing, setIsEditing] = useState(false);
  const [name, setName] = useState(category.name);
  const [isBusy, setIsBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isStale, setIsStale] = useState(false);

  async function apply(change: { name?: string; is_active?: boolean }): Promise<void> {
    setIsBusy(true);
    setError(null);
    setIsStale(false);
    try {
      onChanged(await api.ticketCategories.update(orgId, category.id, { ...change, expected_version: category.version }));
      setIsEditing(false);
    } catch (err) {
      const stale = err instanceof ApiRequestError && err.status === 409;
      setIsStale(stale);
      setError(
        stale
          ? "Someone else changed this category. Reload the page and try again."
          : messageOf(err, "Couldn't update this category."),
      );
    } finally {
      setIsBusy(false);
    }
  }

  function handleRename(event: FormEvent): void {
    event.preventDefault();
    if (name.trim() && name.trim() !== category.name) void apply({ name: name.trim() });
  }

  function handleToggle(): void {
    if (category.is_active) {
      if (!window.confirm(`Deactivate "${category.name}"? Members can no longer open tickets in it. Existing tickets are kept.`)) {
        return;
      }
    }
    void apply({ is_active: !category.is_active });
  }

  return (
    <li>
      <div className={styles.row}>
        {isEditing ? (
          <form className={styles.row} onSubmit={handleRename}>
            <input
              value={name}
              onChange={(event) => setName(event.target.value)}
              aria-label={`New name for ${category.name}`}
              maxLength={100}
              required
            />
            <button type="submit" aria-busy={isBusy || undefined} disabled={isBusy || !name.trim()}>
              <T>Save</T>
            </button>
            <button type="button" onClick={() => setIsEditing(false)} disabled={isBusy}>
              <T>Cancel</T>
            </button>
          </form>
        ) : (
          <>
            <span className={category.is_active ? undefined : styles.inactive}>
              {category.name}
              {!category.is_active && " (inactive)"}
            </span>
            <button type="button" onClick={() => setIsEditing(true)} disabled={isBusy}>
              <T>Rename</T>
            </button>
            <button type="button" onClick={handleToggle} disabled={isBusy}>
              {category.is_active ? tr("Deactivate") : tr("Reactivate")}
            </button>
          </>
        )}
      </div>
      {error && (
        <p role="alert">
          {error}{" "}
          {isStale && (
            <button type="button" onClick={() => window.location.reload()}>
              <T>Reload</T>
            </button>
          )}
        </p>
      )}
    </li>
  );
}

function GuildCategories({ orgId, guild }: { orgId: string; guild: DiscordGuildLink }) {
  const [categories, setCategories] = useState<TicketCategory[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.ticketCategories
      .listForGuild(orgId, guild.discord_guild_id)
      .then((result) => {
        if (!cancelled) setCategories(result);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(messageOf(err, "Couldn't load ticket categories."));
      });
    return () => {
      cancelled = true;
    };
  }, [orgId, guild.discord_guild_id]);

  if (error) return <ErrorState message={error} />;
  if (categories === null) return <LoadingState label="Loading ticket categories…" />;
  if (categories.length === 0) {
    return <p className={styles.muted}><T>No ticket categories yet. Create one in Discord with /ticket-category-create.</T></p>;
  }
  return (
    <ul className={styles.categories} aria-label={`Ticket categories in ${guild.discord_guild_name}`}>
      {categories.map((category) => (
        <CategoryRow
          key={category.id}
          orgId={orgId}
          category={category}
          onChanged={(updated) => setCategories((prev) => prev?.map((c) => (c.id === updated.id ? updated : c)) ?? prev)}
        />
      ))}
    </ul>
  );
}

/**
 * /discord — link a Discord server (a one-time setup code used with /guilddesk-setup), see and
 * unlink linked servers, and rename or deactivate each server's ticket categories. Every action is
 * permission-checked by the API (discord:manage_integration, ticket:manage_categories).
 */
export function DiscordPage() {
  const { user } = useAuth();
  const orgId = user?.org_id;
  const [links, setLinks] = useState<DiscordGuildLink[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [setupCode, setSetupCode] = useState<DiscordSetupCode | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    if (!orgId) return;
    let cancelled = false;
    setLoadError(null);
    api.discord
      .listGuildLinks(orgId)
      .then((result) => {
        if (!cancelled) setLinks(result);
      })
      .catch((err: unknown) => {
        if (!cancelled) setLoadError(messageOf(err, "Couldn't load linked Discord servers."));
      });
    return () => {
      cancelled = true;
    };
  }, [orgId, reloadToken]);

  async function handleCreateCode(): Promise<void> {
    if (!orgId) return;
    setIsBusy(true);
    setActionError(null);
    try {
      setSetupCode(await api.discord.createSetupCode(orgId));
    } catch (err) {
      setActionError(messageOf(err, "Couldn't create a setup code."));
    } finally {
      setIsBusy(false);
    }
  }

  async function handleUnlink(link: DiscordGuildLink): Promise<void> {
    if (!orgId) return;
    if (!window.confirm(`Unlink "${link.discord_guild_name}"? The bot stops handling tickets there until it is linked again.`)) {
      return;
    }
    setIsBusy(true);
    setActionError(null);
    try {
      await api.discord.unlink(orgId, link.id);
      setReloadToken((n) => n + 1);
    } catch (err) {
      setActionError(messageOf(err, "Couldn't unlink this server."));
    } finally {
      setIsBusy(false);
    }
  }

  const active = (links ?? []).filter((link) => link.status === "active" && !link.revoked_at);

  return (
    <div>
      <h1><T>Discord</T></h1>

      <section className={styles.section} aria-labelledby="link-server">
        <h2 id="link-server"><T>Link a Discord server</T></h2>
        <ol>
          <li><T>Add the GuildDesk bot to your server.</T></li>
          <li><T>Create a one-time setup code here.</T></li>
          <li>
            <T>In your server, run</T> <code>/guilddesk-setup</code> <T>and enter the code. You need the Manage Server permission.</T>
          </li>
        </ol>
        <button type="button" className="primary" onClick={() => void handleCreateCode()} disabled={isBusy}>
          <T>Create setup code</T>
        </button>
        {setupCode && (
          <div className={styles.card} role="status">
            <p>Your setup code (shown only once):</p>
            <p className={styles.code}>{setupCode.raw_code}</p>
            <p className={styles.muted}>Expires {new Date(setupCode.expires_at).toLocaleString(dateLocale())}.</p>
            <p>
              <a href={setupCode.invite_url} target="_blank" rel="noopener noreferrer">
                <T>Add the GuildDesk bot to a server</T>
              </a>
            </p>
          </div>
        )}
        {actionError && <ErrorState message={actionError} />}
      </section>

      <section className={styles.section} aria-labelledby="linked-servers">
        <h2 id="linked-servers"><T>Linked servers</T></h2>
        {loadError ? (
          <ErrorState message={loadError} onRetry={() => setReloadToken((n) => n + 1)} />
        ) : links === null ? (
          <LoadingState label="Loading linked servers…" />
        ) : active.length === 0 ? (
          <EmptyState message="No Discord server is linked yet." />
        ) : (
          active.map((link) => (
            <div key={link.id} className={styles.card}>
              <div className={styles.row}>
                <strong>{link.discord_guild_name}</strong>
                <span className={styles.muted}>Linked {new Date(link.linked_at).toLocaleDateString(dateLocale())}</span>
                <button className="danger" type="button" onClick={() => void handleUnlink(link)} disabled={isBusy}>
                  <T>Unlink</T>
                </button>
              </div>
              {orgId && (
                <>
                  <h3><T>Ticket categories</T></h3>
                  <GuildCategories orgId={orgId} guild={link} />
                </>
              )}
            </div>
          ))
        )}
      </section>
    </div>
  );
}
