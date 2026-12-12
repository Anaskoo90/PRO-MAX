import { useAuth } from "../auth/AuthContext";
import { useI18n } from "./I18n";

/** Language switch for the signed-out pages (sign in, sign up, ...): the app's top bar has its own. */
export function SignedOutLanguageToggle() {
  const { status } = useAuth();
  const { language, setLanguage } = useI18n();
  if (status === "authenticated") return null;
  return (
    <button
      type="button"
      lang={language === "ar" ? "en" : "ar"}
      onClick={() => setLanguage(language === "ar" ? "en" : "ar")}
      style={{
        position: "fixed",
        insetBlockStart: 12,
        insetInlineEnd: 12,
        padding: "6px 12px",
        borderRadius: 6,
        border: "1px solid var(--color-border)",
        background: "var(--color-surface)",
        color: "var(--color-text)",
        cursor: "pointer",
        zIndex: 10,
      }}
    >
      {language === "ar" ? "English" : "العربية"}
    </button>
  );
}
