import { useEffect, useState, type FormEvent } from "react";
import { ApiRequestError, type Organization, type Session, type TotpEnrollment } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { AccountSettings } from "./AccountSettings";
import { takeEmailChangeTokenFromUrl } from "./accountSettingsHelpers";
import styles from "./SettingsPage.module.css";
import { T, dateLocale, tr } from "../i18n/I18n";

type SectionId = "general" | "account" | "security";

const SECTIONS: { id: SectionId; label: string }[] = [
  { id: "general", label: "General" },
  { id: "account", label: "Account" },
  { id: "security", label: "Security" },
];

export function SettingsPage() {
  const { user } = useAuth();
  const orgId = user?.org_id;
  // A confirmation link from an email-change email opens the Account tab with the code filled in.
  const [emailChangeToken] = useState(takeEmailChangeTokenFromUrl);
  const [activeSection, setActiveSection] = useState<SectionId>(emailChangeToken ? "account" : "general");
  const [organization, setOrganization] = useState<Organization | null>(null);
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [description, setDescription] = useState("");
  const [logoUrl, setLogoUrl] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [isSaving, setIsSaving] = useState(false);

  // --- Security tab: MFA -------------------------------------------------
  const [mfaEnabled, setMfaEnabled] = useState<boolean | null>(null);
  const [isLoadingMfaStatus, setIsLoadingMfaStatus] = useState(true);
  const [mfaStatusError, setMfaStatusError] = useState<string | null>(null);
  const [enrollment, setEnrollment] = useState<TotpEnrollment | null>(null);
  const [enrollmentCode, setEnrollmentCode] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [mfaActionError, setMfaActionError] = useState<string | null>(null);
  const [isMfaActionPending, setIsMfaActionPending] = useState(false);
  const [isDisableMfaOpen, setIsDisableMfaOpen] = useState(false);
  const [disableMfaCode, setDisableMfaCode] = useState("");

  // --- Security tab: sessions ---------------------------------------------
  const [sessions, setSessions] = useState<Session[] | null>(null);
  const [isLoadingSessions, setIsLoadingSessions] = useState(true);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [revokingSessionId, setRevokingSessionId] = useState<string | null>(null);

  useEffect(() => {
    if (!orgId) return;
    let cancelled = false;
    setIsLoading(true);
    setLoadError(null);

    api.organizations
      .get(orgId)
      .then((org) => {
        if (cancelled) return;
        setOrganization(org);
        setName(org.name);
        setSlug(org.slug);
        setDescription(org.description ?? "");
        setLogoUrl(org.logo_url ?? "");
      })
      .catch((err: unknown) => {
        if (!cancelled) setLoadError(err instanceof ApiRequestError ? err.message : "Failed to load organization.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [orgId]);

  function loadMfaStatus(): void {
    setIsLoadingMfaStatus(true);
    setMfaStatusError(null);
    api.auth
      .getMyProfile()
      .then((profile) => setMfaEnabled(profile.mfa_enabled))
      .catch((err: unknown) => {
        setMfaStatusError(err instanceof ApiRequestError ? err.message : "Failed to load MFA status.");
      })
      .finally(() => setIsLoadingMfaStatus(false));
  }

  function loadSessions(): void {
    setIsLoadingSessions(true);
    setSessionsError(null);
    api.auth
      .listSessions()
      .then((result) => setSessions(result))
      .catch((err: unknown) => {
        setSessionsError(err instanceof ApiRequestError ? err.message : "Failed to load active sessions.");
      })
      .finally(() => setIsLoadingSessions(false));
  }

  useEffect(() => {
    if (activeSection !== "security") return;
    loadMfaStatus();
    loadSessions();
    // Re-run whenever the Security tab is opened, so returning to it after
    // enabling/disabling MFA elsewhere (or in another tab) shows current state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSection]);

  async function handleStartEnrollment(): Promise<void> {
    setMfaActionError(null);
    setIsMfaActionPending(true);
    try {
      const result = await api.auth.startTotpEnrollment();
      setEnrollment(result);
    } catch (err) {
      setMfaActionError(err instanceof ApiRequestError ? err.message : "Couldn't start MFA enrollment.");
    } finally {
      setIsMfaActionPending(false);
    }
  }

  async function handleConfirmEnrollment(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!enrollment || !enrollmentCode.trim()) return;
    setMfaActionError(null);
    setIsMfaActionPending(true);
    try {
      const codes = await api.auth.confirmTotpEnrollment(enrollment.factor_id, enrollmentCode.trim());
      setRecoveryCodes(codes.recovery_codes);
      setEnrollment(null);
      setEnrollmentCode("");
      setMfaEnabled(true);
    } catch (err) {
      setMfaActionError(err instanceof ApiRequestError ? err.message : "That code didn't work — try again.");
    } finally {
      setIsMfaActionPending(false);
    }
  }

  async function handleDisableMfa(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!disableMfaCode.trim()) return;
    setMfaActionError(null);
    setIsMfaActionPending(true);
    try {
      await api.auth.disableMfa(disableMfaCode.trim());
      setMfaEnabled(false);
      setRecoveryCodes(null);
      setDisableMfaCode("");
      setIsDisableMfaOpen(false);
    } catch (err) {
      setMfaActionError(err instanceof ApiRequestError ? err.message : "Couldn't disable MFA.");
    } finally {
      setIsMfaActionPending(false);
    }
  }

  async function handleRevokeSession(session: Session): Promise<void> {
    if (!window.confirm("Sign out this session? The device using it will be signed out immediately.")) return;
    setSessionsError(null);
    setRevokingSessionId(session.id);
    try {
      await api.auth.revokeSession(session.id);
      setSessions((prev) => (prev ? prev.filter((s) => s.id !== session.id) : prev));
    } catch (err) {
      setSessionsError(err instanceof ApiRequestError ? err.message : "Couldn't revoke that session.");
    } finally {
      setRevokingSessionId(null);
    }
  }

  async function handleSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!orgId) return;
    setSaveError(null);
    setSaveSuccess(false);
    setIsSaving(true);
    try {
      const updated = await api.organizations.update(orgId, {
        name: name.trim(),
        slug: slug.trim(),
        description,
        logo_url: logoUrl,
      });
      setOrganization(updated);
      setSaveSuccess(true);
    } catch (err) {
      setSaveError(err instanceof ApiRequestError ? err.message : "Failed to save changes.");
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <div>
      <h1><T>Organization Settings</T></h1>
      <div className={styles.layout}>
        <nav className={styles.sectionNav}>
          {SECTIONS.map((section) => (
            <button
              key={section.id}
              type="button"
              className={activeSection === section.id ? styles.sectionActive : styles.section}
              onClick={() => setActiveSection(section.id)}
            >
              {tr(section.label)}
            </button>
          ))}
        </nav>
        <div className={styles.content}>
          {loadError && <ErrorState message={loadError} />}

          {activeSection === "general" &&
            (isLoading ? (
              <LoadingState label="Loading organization…" />
            ) : (
              organization && (
                <form className={styles.form} onSubmit={handleSubmit}>
                  <label className={styles.field}>
                    <T>Name</T>
                    <input value={name} onChange={(event) => setName(event.target.value)} required />
                  </label>
                  <label className={styles.field}>
                    <T>Slug</T>
                    <input value={slug} onChange={(event) => setSlug(event.target.value)} required />
                  </label>
                  <p className={styles.hint}><T>Used to sign in — changing it changes what members type at login.</T></p>
                  <label className={styles.field}>
                    <T>Description</T>
                    <textarea
                      value={description}
                      onChange={(event) => setDescription(event.target.value)}
                      rows={3}
                    />
                  </label>
                  <label className={styles.field}>
                    <T>Logo URL</T>
                    <input
                      type="url"
                      value={logoUrl}
                      onChange={(event) => setLogoUrl(event.target.value)}
                      placeholder="https://…"
                    />
                  </label>
                  <p className={styles.hint}>
                    <T>GuildDesk links to an image you host elsewhere — uploading a logo file directly isn't supported yet.</T>
                  </p>
                  <p className={styles.readOnlyRow}>
                    <T>Status:</T> <strong>{tr(organization.status)}</strong>
                  </p>
                  {saveError && <ErrorState message={saveError} />}
                  {saveSuccess && <p className={styles.success}><T>Saved.</T></p>}
                  <button type="submit" aria-busy={isSaving || undefined} disabled={isSaving}>
                    {isSaving ? tr("Saving…") : tr("Save changes")}
                  </button>
                </form>
              )
            ))}

          {activeSection === "account" && <AccountSettings initialEmailChangeToken={emailChangeToken} />}

          {activeSection === "security" && (
            <div className={styles.securityLayout}>
              <section className={styles.securitySection}>
                <h2><T>Two-factor authentication</T></h2>
                {mfaStatusError ? (
                  <ErrorState message={mfaStatusError} onRetry={loadMfaStatus} />
                ) : isLoadingMfaStatus ? (
                  <LoadingState label="Loading MFA status…" />
                ) : recoveryCodes ? (
                  <div>
                    <p className={styles.success}><T>Two-factor authentication is now enabled.</T></p>
                    <p><T>Save these recovery codes somewhere safe — each one can be used once if you lose access to your authenticator app.</T></p>
                    <ul className={styles.recoveryCodeList}>
                      {recoveryCodes.map((code) => (
                        <li key={code}>{code}</li>
                      ))}
                    </ul>
                    <button type="button" onClick={() => setRecoveryCodes(null)}>
                      <T>Done</T>
                    </button>
                  </div>
                ) : enrollment ? (
                  <form className={styles.form} onSubmit={(event) => void handleConfirmEnrollment(event)}>
                    <p><T>Scan this into your authenticator app, or enter the code manually:</T></p>
                    <p className={styles.secretCode}>{enrollment.secret}</p>
                    <label className={styles.field}>
                      <T>Enter the 6-digit code from your app</T>
                      <input
                        value={enrollmentCode}
                        onChange={(event) => setEnrollmentCode(event.target.value)}
                        inputMode="numeric"
                        autoFocus
                        required
                      />
                    </label>
                    {mfaActionError && <ErrorState message={mfaActionError} />}
                    <div className={styles.inlineActions}>
                      <button type="submit" aria-busy={isMfaActionPending || undefined} disabled={isMfaActionPending || !enrollmentCode.trim()}>
                        {isMfaActionPending ? tr("Confirming…") : tr("Confirm")}
                      </button>
                      <button type="button" onClick={() => setEnrollment(null)} disabled={isMfaActionPending}>
                        <T>Cancel</T>
                      </button>
                    </div>
                  </form>
                ) : mfaEnabled ? (
                  <div>
                    <p><T>Two-factor authentication is currently</T> <strong><T>enabled</T></strong> <T>for your account.</T></p>
                    {mfaActionError && <ErrorState message={mfaActionError} />}
                    {isDisableMfaOpen ? (
                      <form className={styles.form} onSubmit={(event) => void handleDisableMfa(event)}>
                        <label className={styles.field}>
                          <T>Authenticator or recovery code</T>
                          <input
                            value={disableMfaCode}
                            onChange={(event) => setDisableMfaCode(event.target.value)}
                            autoComplete="one-time-code"
                            inputMode="numeric"
                            autoFocus
                            required
                          />
                        </label>
                        <div className={styles.inlineActions}>
                          <button type="submit" aria-busy={isMfaActionPending || undefined} disabled={isMfaActionPending || !disableMfaCode.trim()}>
                            {isMfaActionPending ? tr("Disabling…") : tr("Confirm disable")}
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setIsDisableMfaOpen(false);
                              setDisableMfaCode("");
                            }}
                            disabled={isMfaActionPending}
                          >
                            <T>Cancel</T>
                          </button>
                        </div>
                      </form>
                    ) : (
                      <button type="button" onClick={() => setIsDisableMfaOpen(true)}>
                        <T>Disable two-factor authentication</T>
                      </button>
                    )}
                  </div>
                ) : (
                  <div>
                    <p><T>Two-factor authentication is currently</T> <strong><T>disabled</T></strong> <T>for your account.</T></p>
                    {mfaActionError && <ErrorState message={mfaActionError} />}
                    <button type="button" onClick={() => void handleStartEnrollment()} disabled={isMfaActionPending}>
                      {isMfaActionPending ? tr("Starting…") : tr("Enable two-factor authentication")}
                    </button>
                  </div>
                )}
              </section>

              <section className={styles.securitySection}>
                <h2><T>Active sessions</T></h2>
                {sessionsError ? (
                  <ErrorState message={sessionsError} onRetry={loadSessions} />
                ) : isLoadingSessions ? (
                  <LoadingState label="Loading active sessions…" />
                ) : !sessions || sessions.length === 0 ? (
                  <EmptyState message="No active sessions." />
                ) : (
                  <ul className={styles.sessionList}>
                    {sessions.map((session) => (
                      <li key={session.id} className={styles.sessionItem}>
                        <div>
                          <p className={styles.sessionDevice}>
                            {session.device_label || "Unknown device"}
                            {session.is_current && <span className={styles.currentSessionBadge}><T>This device</T></span>}
                          </p>
                          <p className={styles.sessionMeta}>
                            {session.ip_address} · signed in {new Date(session.created_at).toLocaleString(dateLocale())}
                          </p>
                        </div>
                        <button className="danger"
                          type="button"
                          onClick={() => void handleRevokeSession(session)}
                          disabled={session.is_current || revokingSessionId === session.id}
                        >
                          {session.is_current
                            ? "Current session"
                            : revokingSessionId === session.id
                              ? "Revoking…"
                              : "Revoke"}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                <p className={styles.hint}>
                  <T>To end this device's current session, use sign out. Other sessions can be revoked here.</T>
                </p>
              </section>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
