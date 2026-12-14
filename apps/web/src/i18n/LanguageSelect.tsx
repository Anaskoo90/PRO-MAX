import { LANGUAGES, useI18n, type Language } from "./I18n";

/** The interface language menu: each language listed in its own language and script. */
export function LanguageSelect({ className }: { className?: string }) {
  const { language, setLanguage } = useI18n();
  return (
    <select
      className={className}
      aria-label="Language / اللغة / Sprache"
      value={language}
      onChange={(event) => setLanguage(event.target.value as Language)}
    >
      {LANGUAGES.map((option) => (
        <option key={option.code} value={option.code} lang={option.code} dir={option.dir}>
          {option.name}
        </option>
      ))}
    </select>
  );
}
