import { useMemo } from "react";

import { useTheme, type ResolvedTheme } from "./theme";

/** CSS custom property behind every themed visualisation colour (values live in styles/tokens.css). */
export const VIZ_VARS = {
  sel: "--viz-sel",
  danger: "--viz-danger",
  warning: "--viz-warning",
  info: "--viz-info",
  exit: "--viz-exit",
  measure: "--viz-measure",
  guide: "--viz-guide",
  glass: "--viz-glass",
  window: "--viz-window",
  avatarCustomer: "--viz-avatar-customer",
  avatarStaff: "--viz-avatar-staff",
  avatarUnknown: "--viz-avatar-unknown",
  queue: "--viz-queue",
  flow: "--viz-flow",
  camera: "--viz-camera",
  cameraFill: "--viz-camera-fill",
  objStroke: "--viz-obj-stroke",
  handleFill: "--viz-handle-fill",
  tableTop: "--viz-table-top",
  planBg: "--plan-bg",
  planGrid: "--plan-grid",
  wall: "--wall",
  text: "--text",
  text2: "--text-2",
} as const;

export type VizKey = keyof typeof VIZ_VARS;
export type VizColors = Record<VizKey, string>;

/** Light values; also the fallback when CSS is not available (tests, SSR). Kept equal to tokens.css by a test. */
export const VIZ_LIGHT: VizColors = {
  sel: "#6E54F5",
  danger: "#D83A48",
  warning: "#F5A524",
  info: "#3BA7F5",
  exit: "#0E9A80",
  measure: "#1FA7D9",
  guide: "#FF4FA3",
  glass: "#9CD4F5",
  window: "#4FA3E0",
  avatarCustomer: "#FF7A45",
  avatarStaff: "#0E9A80",
  avatarUnknown: "#B9A79D",
  queue: "#F5A524",
  flow: "#6E54F5",
  camera: "#3BA7F5",
  cameraFill: "rgba(59, 167, 245, 0.12)",
  objStroke: "rgba(43, 29, 22, 0.45)",
  handleFill: "#FFFFFF",
  tableTop: "#FFFFFF",
  planBg: "#FFFCF8",
  planGrid: "#F3E7DB",
  wall: "#4A3A33",
  text: "#2B1D16",
  text2: "#76604F",
};

export const VIZ_DARK: VizColors = {
  sel: "#A08CFF",
  danger: "#FF6B6E",
  warning: "#FFC46B",
  info: "#6CC3FF",
  exit: "#3DD6B5",
  measure: "#6AD0F5",
  guide: "#FF7CBF",
  glass: "#6FB4DA",
  window: "#79BDF0",
  avatarCustomer: "#FF9466",
  avatarStaff: "#3DD6B5",
  avatarUnknown: "#8F7A72",
  queue: "#FFC46B",
  flow: "#A08CFF",
  camera: "#6CC3FF",
  cameraFill: "rgba(108, 195, 255, 0.12)",
  objStroke: "rgba(251, 239, 230, 0.45)",
  handleFill: "#221820",
  tableTop: "#3A2B35",
  planBg: "#1B1319",
  planGrid: "#2A1F27",
  wall: "#F1DFD3",
  text: "#FBEFE6",
  text2: "#C9B3A7",
};

/** Layout diff colours (same in both themes; CSS: --diff-*). */
export const DIFF_COLORS = { added: "#0E9A80", removed: "#D83A48", moved: "#F5A524", resized: "#6E54F5", ghost: "#B9A79D" } as const;

/** 3D scene lights (warm in both themes). */
export const LIGHTS_3D = { sky: "#FFF4EA", ground: "#6B5A66", directional: "#FFE8D6" } as const;

/** Heat ramp stops at t = 0.25, 0.5, 0.75 and 1 (t = 0 is fully transparent). CSS: --heat-1..4. */
export const HEAT_STOPS = ["#FFE29A", "#FFB547", "#FF6A3D", "#D93B5C"] as const;

export interface VizPalette extends VizColors {
  diff: { added: string; removed: string; moved: string; resized: string; ghost: string };
  /** Distinct colours for walking routes / flows, in order. */
  routes: string[];
  lights: { sky: string; ground: string; directional: string };
}

function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

const HEAT_RGB = HEAT_STOPS.map(hexToRgb);

/**
 * Heat ramp as [r, g, b, a] (rgb 0-255, alpha 0-1) for canvas / three.js use. `t` is clamped to 0-1;
 * 0 is transparent, the first quarter fades the lightest colour in, then the stops blend linearly.
 */
export function heatRgba(t: number): [number, number, number, number] {
  const x = Number.isFinite(t) ? Math.min(1, Math.max(0, t)) : 0;
  if (x <= 0.25) return [...HEAT_RGB[0], x / 0.25];
  const u = (x - 0.25) / 0.25; // 0..3 across the three remaining segments
  const i = Math.min(2, Math.floor(u));
  const f = u - i;
  const a = HEAT_RGB[i];
  const b = HEAT_RGB[i + 1];
  return [Math.round(a[0] + (b[0] - a[0]) * f), Math.round(a[1] + (b[1] - a[1]) * f), Math.round(a[2] + (b[2] - a[2]) * f), 1];
}

/** The shared heat colour for the 2D plan and the 3D view: `heatColor(t, alpha?)` → "rgba(…)". */
export function heatColor(t: number, alpha = 1): string {
  const [r, g, b, a] = heatRgba(t);
  const k = Math.min(1, Math.max(0, alpha));
  return `rgba(${r}, ${g}, ${b}, ${Math.round(a * k * 1000) / 1000})`;
}

/** Reads one CSS custom property from <html> ("" when there is no DOM). */
export function readCssVar(name: string): string {
  if (typeof document === "undefined") return "";
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/**
 * Resolves the palette from the CSS tokens (or from `getVar`, for tests). Entries that cannot be read fall back
 * to the constants of `theme`.
 */
export function readVizPalette(getVar?: (cssVar: string) => string, theme: ResolvedTheme = "light"): VizPalette {
  let read = getVar;
  if (!read && typeof document !== "undefined") {
    const cs = getComputedStyle(document.documentElement);
    read = (name) => cs.getPropertyValue(name);
  }
  const fallback = theme === "dark" ? VIZ_DARK : VIZ_LIGHT;
  const colors = {} as VizColors;
  for (const key of Object.keys(VIZ_VARS) as VizKey[]) colors[key] = (read?.(VIZ_VARS[key]) ?? "").trim() || fallback[key];
  return {
    ...colors,
    diff: { ...DIFF_COLORS },
    routes: [colors.flow, colors.exit, colors.guide, colors.avatarCustomer],
    lights: { ...LIGHTS_3D },
  };
}

/** Resolved visualisation colours for three.js / canvas; re-read whenever the theme changes. */
export function useVizPalette(): VizPalette {
  const resolved = useTheme((s) => s.resolved);
  return useMemo(() => readVizPalette(undefined, resolved), [resolved]);
}
