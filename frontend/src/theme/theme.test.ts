import { describe, expect, it } from "vitest";

import { initTheme, parseThemeMode, resolveTheme, THEME_COLOR, useTheme } from "./theme";

describe("theme helpers", () => {
  it("parses stored modes, defaulting to system", () => {
    expect(parseThemeMode("light")).toBe("light");
    expect(parseThemeMode("dark")).toBe("dark");
    expect(parseThemeMode("system")).toBe("system");
    expect(parseThemeMode(null)).toBe("system");
    expect(parseThemeMode("purple")).toBe("system");
    expect(parseThemeMode(1)).toBe("system");
  });

  it("resolves system mode from the OS preference", () => {
    expect(resolveTheme("system", true)).toBe("dark");
    expect(resolveTheme("system", false)).toBe("light");
    expect(resolveTheme("light", true)).toBe("light");
    expect(resolveTheme("dark", false)).toBe("dark");
  });

  it("matches the --bg tokens for the browser chrome colour", () => {
    expect(THEME_COLOR).toEqual({ light: "#FFF8F1", dark: "#150E13" });
  });

  it("works without a DOM (tests, SSR)", () => {
    expect(() => initTheme()).not.toThrow();
    const { mode, resolved } = useTheme.getState();
    expect(mode).toBe("system");
    expect(resolved).toBe("light");
    useTheme.getState().setMode("dark");
    expect(useTheme.getState()).toMatchObject({ mode: "dark", resolved: "dark" });
    useTheme.getState().setMode("system");
    expect(useTheme.getState()).toMatchObject({ mode: "system", resolved: "light" });
  });
});
