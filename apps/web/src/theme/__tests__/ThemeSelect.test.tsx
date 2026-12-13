import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { ThemeSelect } from "../ThemeSelect";
import { THEME_STORAGE_KEY, applyThemeChoice, readThemeChoice } from "../theme";

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

describe("theme", () => {
  it("follows the device by default: no data-theme, nothing saved", () => {
    expect(readThemeChoice()).toBe("system");
    applyThemeChoice(readThemeChoice());
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it("saves an explicit choice, and going back to System forgets it", async () => {
    render(<ThemeSelect />);
    const select = screen.getByRole("combobox", { name: "Theme" });
    expect(select).toHaveValue("system");

    await userEvent.selectOptions(select, "light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
    expect(readThemeChoice()).toBe("light");

    await userEvent.selectOptions(select, "dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

    await userEvent.selectOptions(select, "system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  });

  it("ignores a stored value it doesn't know", () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, "purple");
    expect(readThemeChoice()).toBe("system");
  });
});
