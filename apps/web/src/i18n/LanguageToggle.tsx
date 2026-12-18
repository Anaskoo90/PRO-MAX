import { useAuth } from "../auth/AuthContext";
import { LanguageSelect } from "./LanguageSelect";
import { ThemeSelect } from "../theme/ThemeSelect";

/** Language switch for the signed-out pages (sign in, sign up, ...): the app's top bar has its own. */
export function SignedOutLanguageToggle() {
  const { status } = useAuth();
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
      <LanguageSelect />
    </div>
  );
}
