import {
  Fragment,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { AR } from "./ar";

export type Language = "en" | "ar";
const STORAGE_KEY = "guilddesk.language";

function initialLanguage(): Language {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === "ar" || saved === "en") return saved;
  } catch {
    // Storage can be unavailable (privacy mode): fall back to the browser's language.
  }
  return typeof navigator !== "undefined" &&
    navigator.language?.toLowerCase().startsWith("ar")
    ? "ar"
    : "en";
}

interface I18nValue {
  language: Language;
  setLanguage: (language: Language) => void;
  t: (text: string) => string;
}

// The language being rendered. <LanguageRoot> remounts the pages when it changes, so plain
// tr() calls (in option lists, label maps, attributes) always see the current value. The
// sign-in state above it is kept.
let currentLanguage: Language = "en";

/** Translates outside JSX text too: tr("Orders"). */
// English text for internal keys (statuses with a prefix); everything else is already English.
const EN: Record<string, string> = {
  sprint_planned: "Planned",
  sprint_active: "Active",
  sprint_completed: "Completed",
  sprint_cancelled: "Cancelled",
  leave_pending: "Pending",
  leave_approved: "Approved",
  leave_rejected: "Rejected",
  leave_cancelled: "Cancelled",
  group_none: "Nothing",
  group_assignee: "Assignee",
  group_priority: "Priority",
  group_label: "Label",
};

export function tr(text: string): string {
  return currentLanguage === "ar" ? (AR[text] ?? EN[text] ?? text) : (EN[text] ?? text);
}

/** Locale for dates and times: Arabic (Egypt) in Arabic, the browser's own otherwise. */
export function dateLocale(): string | undefined {
  return currentLanguage === "ar" ? "ar-EG" : undefined;
}

const I18nContext = createContext<I18nValue>({
  language: "en",
  setLanguage: () => undefined,
  t: (text) => text,
});

/** Interface language (English or Arabic) and direction (rtl for Arabic) for the whole app. */
export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguageState] = useState<Language>(initialLanguage);

  useEffect(() => {
    document.documentElement.lang = language;
    document.documentElement.dir = language === "ar" ? "rtl" : "ltr";
  }, [language]);

  const setLanguage = useCallback((next: Language) => {
    setLanguageState(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // Not saved; the choice still applies until the page is closed.
    }
  }, []);

  const value = useMemo<I18nValue>(
    () => ({
      language,
      setLanguage,
      t: (text: string) => (language === "ar" ? (AR[text] ?? EN[text] ?? text) : (EN[text] ?? text)),
    }),
    [language, setLanguage],
  );
  currentLanguage = language;
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/** Remounts its children when the language changes (wrap the routes, not the auth state). */
export function LanguageRoot({ children }: { children: ReactNode }) {
  const { language } = useI18n();
  return <Fragment key={language}>{children}</Fragment>;
}

export function useI18n(): I18nValue {
  return useContext(I18nContext);
}

export function useT(): (text: string) => string {
  return useContext(I18nContext).t;
}

/** Translated text for JSX: <T>Orders</T>. */
export function T({ children }: { children: string }) {
  useT(); // re-render on language change
  return <>{tr(children)}</>;
}
