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
import { DE } from "./de";

export type Language = "en" | "ar" | "de";

/** The interface languages, each named in its own language (for the language menu). */
export const LANGUAGES: { code: Language; name: string; dir: "ltr" | "rtl" }[] = [
  { code: "en", name: "English", dir: "ltr" },
  { code: "ar", name: "العربية", dir: "rtl" },
  { code: "de", name: "Deutsch", dir: "ltr" },
];

const DICTIONARIES: Partial<Record<Language, Record<string, string>>> = { ar: AR, de: DE };
const STORAGE_KEY = "guilddesk.language";

function initialLanguage(): Language {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === "ar" || saved === "en" || saved === "de") return saved;
  } catch {
    // Storage can be unavailable (privacy mode): fall back to the browser's language.
  }
  const browser = typeof navigator !== "undefined" ? navigator.language?.toLowerCase() ?? "" : "";
  if (browser.startsWith("ar")) return "ar";
  if (browser.startsWith("de")) return "de";
  return "en";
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

function translate(language: Language, text: string): string {
  return DICTIONARIES[language]?.[text] ?? EN[text] ?? text;
}

export function tr(text: string): string {
  return translate(currentLanguage, text);
}

/** Locale for dates and times: Arabic (Egypt) in Arabic, German in German, the browser's own otherwise. */
export function dateLocale(): string | undefined {
  if (currentLanguage === "ar") return "ar-EG";
  if (currentLanguage === "de") return "de-DE";
  return undefined;
}

const I18nContext = createContext<I18nValue>({
  language: "en",
  setLanguage: () => undefined,
  t: (text) => text,
});

/** Interface language (English, Arabic or German) and direction (rtl for Arabic) for the whole app. */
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
      t: (text: string) => translate(language, text),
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
