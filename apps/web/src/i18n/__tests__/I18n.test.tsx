import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { I18nProvider, LanguageRoot, T, tr, useI18n } from "../I18n";

function Switch() {
  const { language, setLanguage } = useI18n();
  return (
    <button type="button" onClick={() => setLanguage(language === "ar" ? "en" : "ar")}>
      switch
    </button>
  );
}

function Page() {
  return (
    <p>
      <T>Orders</T> / {tr("Payment pending")} / <T>Not in the dictionary</T>
    </p>
  );
}

function renderApp() {
  return render(
    <I18nProvider>
      <Switch />
      <LanguageRoot>
        <Page />
      </LanguageRoot>
    </I18nProvider>,
  );
}

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.dir = "";
});

describe("I18n", () => {
  it("shows English by default, left to right", () => {
    renderApp();
    expect(screen.getByText("Orders / Payment pending / Not in the dictionary")).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("ltr");
  });

  it("switches to Arabic, right to left, keeps unknown text, and remembers the choice", () => {
    renderApp();
    act(() => screen.getByRole("button", { name: "switch" }).click());
    expect(screen.getByText("الطلبات / في انتظار الدفع / Not in the dictionary")).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("ar");
    expect(window.localStorage.getItem("guilddesk.language")).toBe("ar");
  });

  it("shows German left to right, and falls back to English for anything untranslated", () => {
    window.localStorage.setItem("guilddesk.language", "de");
    renderApp();
    expect(screen.getByText("Bestellungen / Zahlung ausstehend / Not in the dictionary")).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("ltr");
    expect(document.documentElement.lang).toBe("de");
  });

  it("has a German translation for every Arabic one", async () => {
    const { AR } = await import("../ar");
    const { DE } = await import("../de");
    expect(Object.keys(AR).filter((key) => !(key in DE))).toEqual([]);
  });

  it("starts in the saved language", () => {
    window.localStorage.setItem("guilddesk.language", "ar");
    renderApp();
    expect(screen.getByText(/^الطلبات/)).toBeInTheDocument();
  });
});
