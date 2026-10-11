import { create } from "zustand";

/** What the user picked; "system" follows the OS setting. */
export type ThemeMode = "light" | "dark" | "system";
/** The theme actually shown. */
export type ResolvedTheme = "light" | "dark";

export const THEME_KEY = "sdt.theme";
export const THEME_MODES: ThemeMode[] = ["light", "dark", "system"];
/** Browser chrome colour per theme (matches --bg in styles/tokens.css). */
export const THEME_COLOR: Record<ResolvedTheme, string> = { light: "#FFF8F1", dark: "#150E13" };

export function parseThemeMode(value: unknown): ThemeMode {
  return value === "light" || value === "dark" || value === "system" ? value : "system";
}

export function resolveTheme(mode: ThemeMode, systemDark: boolean): ResolvedTheme {
  return mode === "system" ? (systemDark ? "dark" : "light") : mode;
}

const hasDom = () => typeof window !== "undefined" && typeof document !== "undefined";

function darkQuery(): MediaQueryList | null {
  return hasDom() && typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : null;
}

function readStoredMode(): ThemeMode {
  try {
    return parseThemeMode(localStorage.getItem(THEME_KEY));
  } catch {
    return "system";
  }
}

/** Mirrors the mode onto <html data-theme> (absent for "system") and the browser chrome colour. */
function applyToDocument(mode: ThemeMode, resolved: ResolvedTheme) {
  if (!hasDom()) return;
  const root = document.documentElement;
  if (mode === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", mode);
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", THEME_COLOR[resolved]);
}

interface ThemeState {
  mode: ThemeMode;
  resolved: ResolvedTheme;
  setMode: (mode: ThemeMode) => void;
}

/** Theme store: `const { mode, resolved, setMode } = useTheme()`; keeps `data-theme` and localStorage in sync. */
export const useTheme = create<ThemeState>((set) => {
  const mode = hasDom() ? readStoredMode() : "system";
  return {
    mode,
    resolved: resolveTheme(mode, !!darkQuery()?.matches),
    setMode: (next) => {
      try {
        localStorage.setItem(THEME_KEY, next);
      } catch {
        /* storage unavailable: the choice lasts for this page only */
      }
      const resolved = resolveTheme(next, !!darkQuery()?.matches);
      applyToDocument(next, resolved);
      set({ mode: next, resolved });
    },
  };
});

let started = false;

/** Applies the stored theme and follows OS and other-tab changes. Call once at startup (main.tsx). */
export function initTheme() {
  if (started || !hasDom()) return;
  started = true;
  const { mode, resolved } = useTheme.getState();
  applyToDocument(mode, resolved);
  darkQuery()?.addEventListener("change", (e) => {
    const s = useTheme.getState();
    if (s.mode !== "system") return;
    const next: ResolvedTheme = e.matches ? "dark" : "light";
    applyToDocument("system", next);
    useTheme.setState({ resolved: next });
  });
  window.addEventListener("storage", (e) => {
    if (e.key !== THEME_KEY) return;
    const next = parseThemeMode(e.newValue);
    const resolved = resolveTheme(next, !!darkQuery()?.matches);
    applyToDocument(next, resolved);
    useTheme.setState({ mode: next, resolved });
  });
}
