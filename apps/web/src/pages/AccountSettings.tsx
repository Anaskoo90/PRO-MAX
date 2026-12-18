import { useEffect, useState, type FormEvent } from "react";
import type { UserProfile } from "@guilddesk/api-client";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import { describeError } from "./accountSettingsHelpers";
import styles from "./SettingsPage.module.css";
import { DiscordAccountSection } from "./DiscordAccountSection";
import { T, tr } from "../i18n/I18n";

export function AccountSettings({ initialEmailChangeToken = "" }: { initialEmailChangeToken?: string }) {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  // username
  const [username, setUsername] = useState("");
  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [usernameSuccess, setUsernameSuccess] = useState<string | null>(null);
  const [isSavingUsername, setIsSavingUsername] = useState(false);

  // email
  const [newEmail, setNewEmail] = useState("");
  const [emailPassword, setEmailPassword] = useState("");
  const [emailToken, setEmailToken] = useState(initialEmailChangeToken);
  const [emailError, setEmailError] = useState<string | null>(null);
  const [emailSuccess, setEmailSuccess] = useState<string | null>(null);
  const [isEmailPending, setIsEmailPending] = useState(false);

  // password
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSuccess, setPasswordSuccess] = useState<string | null>(null);
  const [isPasswordPending, setIsPasswordPending] = useState(false);

  function loadProfile(): void {
    setLoadError(null);
    api.auth
      .getMyProfile()
      .then((result) => {
        setProfile(result);
        setUsername(result.username ?? "");
      })
      .catch((err: unknown) => setLoadError(describeError(err, "Failed to load your account.")));
  }

  useEffect(loadProfile, []);

  async function handleUsername(event: FormEvent): Promise<void> {
    event.preventDefault();
    setUsernameError(null);
    setUsernameSuccess(null);
    setIsSavingUsername(true);
    try {
      const updated = await api.auth.changeUsername(username.trim());
      setProfile(updated);
      setUsername(updated.username ?? "");
      setUsernameSuccess(`Your username is now ${updated.username}.`);
    } catch (err) {
      setUsernameError(describeError(err, "Couldn't change your username."));
    } finally {
      setIsSavingUsername(false);
    }
  }

  async function handleRequestEmailChange(event: FormEvent): Promise<void> {
    event.preventDefault();
    setEmailError(null);
    setEmailSuccess(null);
    setIsEmailPending(true);
    try {
      const address = newEmail.trim();
      await api.auth.requestEmailChange(address, emailPassword);
      setEmailPassword("");
      setEmailSuccess(
        `We sent a confirmation link to ${address}. Your email address changes only after you confirm it.`,
      );
    } catch (err) {
      setEmailError(describeError(err, "Couldn't start the email change."));
    } finally {
      setIsEmailPending(false);
    }
  }

  async function handleConfirmEmailChange(event: FormEvent): Promise<void> {
    event.preventDefault();
    setEmailError(null);
    setEmailSuccess(null);
    setIsEmailPending(true);
    try {
      const updated = await api.auth.confirmEmailChange(emailToken.trim());
      setProfile(updated);
      setEmailToken("");
      setNewEmail("");
      setEmailSuccess(`Your email address is now ${updated.email}. Your other devices were signed out.`);
    } catch (err) {
      setEmailError(describeError(err, "Couldn't confirm the email change."));
    } finally {
      setIsEmailPending(false);
    }
  }

  async function handlePassword(event: FormEvent): Promise<void> {
    event.preventDefault();
    setPasswordError(null);
    setPasswordSuccess(null);
    if (newPassword !== confirmPassword) {
      setPasswordError("The new passwords don't match.");
      return;
    }
    setIsPasswordPending(true);
    try {
      await api.auth.changePassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setPasswordSuccess("Password changed. Your other devices were signed out.");
    } catch (err) {
      setPasswordError(describeError(err, "Couldn't change your password."));
    } finally {
      setIsPasswordPending(false);
    }
  }

  if (loadError) return <ErrorState message={loadError} onRetry={loadProfile} />;
  if (!profile) return <LoadingState label="Loading your account…" />;

  return (
    <div className={styles.securityLayout}>
      <section className={styles.securitySection} aria-labelledby="account-username">
        <h2 id="account-username"><T>Username</T></h2>
        <form className={styles.form} onSubmit={(event) => void handleUsername(event)}>
          <label className={styles.field}>
            <T>Username</T>
            <input
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              autoComplete="username"
              minLength={3}
              maxLength={32}
              required
            />
          </label>
          <p className={styles.hint}>
            <T>3–32 characters: letters, digits, “.”, “_” or “-”. Unique in your organization.</T>
          </p>
          {usernameError && <ErrorState message={usernameError} />}
          {usernameSuccess && <p className={styles.success}>{usernameSuccess}</p>}
          <button type="submit" aria-busy={isSavingUsername || undefined} disabled={isSavingUsername || !username.trim()}>
            {isSavingUsername ? tr("Saving…") : tr("Save username")}
          </button>
        </form>
      </section>

      <section className={styles.securitySection} aria-labelledby="account-email">
        <h2 id="account-email"><T>Email address</T></h2>
        <p className={styles.readOnlyRow}>
          <T>Current:</T> <strong>{profile.email}</strong>
        </p>
        <form className={styles.form} onSubmit={(event) => void handleRequestEmailChange(event)}>
          <label className={styles.field}>
            <T>New email address</T>
            <input
              type="email"
              value={newEmail}
              onChange={(event) => setNewEmail(event.target.value)}
              autoComplete="email"
              required
            />
          </label>
          <label className={styles.field}>
            <T>Current password</T>
            <input
              type="password"
              value={emailPassword}
              onChange={(event) => setEmailPassword(event.target.value)}
              autoComplete="current-password"
              required
            />
          </label>
          <button type="submit" aria-busy={isEmailPending || undefined} disabled={isEmailPending || !newEmail.trim() || !emailPassword}>
            {isEmailPending ? tr("Sending…") : tr("Send confirmation link")}
          </button>
        </form>
        <form className={styles.form} onSubmit={(event) => void handleConfirmEmailChange(event)}>
          <label className={styles.field}>
            <T>Confirmation code from the email</T>
            <input value={emailToken} onChange={(event) => setEmailToken(event.target.value)} autoComplete="off" />
          </label>
          <button type="submit" aria-busy={isEmailPending || undefined} disabled={isEmailPending || !emailToken.trim()}>
            {isEmailPending ? tr("Confirming…") : tr("Confirm new email")}
          </button>
        </form>
        {initialEmailChangeToken && emailToken === initialEmailChangeToken && !emailSuccess && !emailError && (
          <p className={styles.readOnlyRow}>
            <T>The code from your confirmation email is filled in. Press “Confirm new email” to finish.</T>
          </p>
        )}
        {emailError && <ErrorState message={emailError} />}
        {emailSuccess && <p className={styles.success}>{emailSuccess}</p>}
      </section>

      <DiscordAccountSection />

      <section className={styles.securitySection} aria-labelledby="account-password">
        <h2 id="account-password"><T>Password</T></h2>
        <form className={styles.form} onSubmit={(event) => void handlePassword(event)}>
          <label className={styles.field}>
            <T>Current password</T>
            <input
              type="password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
              autoComplete="current-password"
              required
            />
          </label>
          <label className={styles.field}>
            <T>New password</T>
            <input
              type="password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              autoComplete="new-password"
              required
            />
          </label>
          <label className={styles.field}>
            <T>Confirm new password</T>
            <input
              type="password"
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
              autoComplete="new-password"
              required
            />
          </label>
          {passwordError && <ErrorState message={passwordError} />}
          {passwordSuccess && <p className={styles.success}>{passwordSuccess}</p>}
          <button type="submit" aria-busy={isPasswordPending || undefined} disabled={isPasswordPending || !currentPassword || !newPassword}>
            {isPasswordPending ? tr("Changing…") : tr("Change password")}
          </button>
        </form>
      </section>
    </div>
  );
}
