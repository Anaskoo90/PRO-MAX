import { useAuth } from "../auth/AuthContext";
import { useI18n } from "./I18n";
import { ThemeSelect } from "../theme/ThemeSelect";

/** Language switch for the signed-out pages (sign in, sign up, ...): the app's top bar has its own. */
export function SignedOutLanguageToggle() {
  const { status } = useAuth();
  const { language, setLanguage } = useI18n();
  if (status === "authenticated") return null;
  return (
    <div
      style={{
        position: "fixed",
        insetBlockStart: 12,
        insetInlineEnd: 12,
        display: "flex",
        gap: 8,
        zIndex: 10,
      }}
    >
      <ThemeSelect />
      <button
        type="button"
        lang={language === "ar" ? "en" : "ar"}
        onClick={() => setLanguage(language === "ar" ? "en" : "ar")}
      >
        {language === "ar" ? "English" : "العربية"}
      </button>
    </div>
  );
}
