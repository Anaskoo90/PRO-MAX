import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { api } from "../api/apiClient";
import { T, tr, useI18n } from "../i18n/I18n";
import { useAuth } from "../auth/AuthContext";
import styles from "./AppShell.module.css";
import { ThemeSelect } from "../theme/ThemeSelect";

type NavItem = { to: string; label: string; end?: boolean };

/**
 * The sidebar: home and inbox on top, then Support, Team, Work and Settings. Same routes and labels
 * as before; every page still enforces its own permissions.
 */
const NAV_GROUPS: { label: string | null; items: NavItem[] }[] = [
  {
    label: null,
    items: [
      { to: "/", label: "Dashboard", end: true },
      { to: "/notifications", label: "Notifications" },
    ],
  },
  { label: "Support", items: [{ to: "/tickets", label: "Tickets" }, { to: "/orders", label: "Orders" }] },
  {
    label: "Team",
    items: [
      { to: "/members", label: "Members" },
      { to: "/invitations", label: "Invitations" },
      { to: "/roles", label: "Roles" },
      { to: "/schedule", label: "Schedule" },
      { to: "/commissions", label: "Commissions" },
    ],
  },
  { label: "Work", items: [{ to: "/work", label: "Work" }] },
  {
    label: "Settings",
    items: [
      { to: "/discord", label: "Discord" },
      { to: "/settings", label: "Settings" },
      { to: "/audit-log", label: "Audit log" },
    ],
  },
];

export function AppShell() {
  const { user, logout } = useAuth();
  const { language, setLanguage } = useI18n();
  const location = useLocation();
  const [unread, setUnread] = useState(0);

  // Unread in-app notifications: refreshed on navigation, when a page changes them, and every minute.
  useEffect(() => {
    let cancelled = false;
    const refresh = () => {
      api.work
        .unreadNotificationCount()
        .then((result) => {
          if (!cancelled) setUnread(result.count);
        })
        .catch(() => undefined);
    };
    refresh();
    const timer = window.setInterval(refresh, 60_000);
    window.addEventListener("guilddesk:notifications-changed", refresh);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      window.removeEventListener("guilddesk:notifications-changed", refresh);
    };
  }, [location.pathname]);

  return (
    <div className={styles.shell}>
      <aside className={styles.sidebar}>
        <div className={styles.brand}>GuildDesk</div>
        <nav className={styles.nav}>
          {NAV_GROUPS.map((group) => (
            <div key={group.label ?? "home"} className={styles.navGroup} role="group" aria-label={group.label ? tr(group.label) : undefined}>
              {group.label && <div className={styles.navGroupLabel} aria-hidden="true">{tr(group.label)}</div>}
              {group.items.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                isActive
                  ? `${styles.navLink} ${styles.navLinkActive}`
                  : styles.navLink
              }
            >
              {tr(item.label)}
              {item.to === "/notifications" && unread > 0 && (
                <span aria-label={`${unread} unread`}> ({unread})</span>
              )}
            </NavLink>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      <div className={styles.main}>
        <header className={styles.topbar}>
          <span className={styles.userEmail}>{user?.email}</span>
          <ThemeSelect className={styles.themeSelect} />
          <button
            type="button"
            className={styles.logoutButton}
            lang={language === "ar" ? "en" : "ar"}
            onClick={() => setLanguage(language === "ar" ? "en" : "ar")}
          >
            {language === "ar" ? "English" : "العربية"}
          </button>
          <button className={styles.logoutButton} onClick={() => void logout()}>
            <T>Sign out</T>
          </button>
        </header>
        <main className={styles.content}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
