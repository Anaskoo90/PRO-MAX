import { useState } from "react";
import { tr } from "../i18n/I18n";
import { readThemeChoice, saveThemeChoice, type ThemeChoice } from "./theme";

/** System / Light / Dark. A native select: keyboard and screen-reader friendly as is. */
export function ThemeSelect({ className }: { className?: string }) {
  const [choice, setChoice] = useState<ThemeChoice>(() => readThemeChoice());
  return (
    <select
      className={className}
      aria-label={tr("Theme")}
      value={choice}
      onChange={(event) => {
        const next = event.target.value as ThemeChoice;
        setChoice(next);
        saveThemeChoice(next);
      }}
    >
      <option value="system">{tr("Theme: System")}</option>
      <option value="light">{tr("Theme: Light")}</option>
      <option value="dark">{tr("Theme: Dark")}</option>
    </select>
  );
}
