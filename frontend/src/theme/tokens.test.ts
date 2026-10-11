import { describe, expect, it } from "vitest";

import { HEAT_STOPS, VIZ_DARK, VIZ_LIGHT, VIZ_VARS } from "./vizPalette";

// Read the stylesheet from disk (CSS imports are stubbed out in tests). The specifier is computed so the
// browser-only TypeScript config needs no Node typings.
const nodeFs = "node:fs";
const { readFileSync } = (await import(/* @vite-ignore */ nodeFs)) as { readFileSync: (path: URL, encoding: "utf8") => string };
const css = readFileSync(new URL("../styles/tokens.css", import.meta.url), "utf8");

/** Custom properties declared in the first `{ … }` block after `selector`. */
function block(selector: string): Record<string, string> {
  const start = css.indexOf(selector);
  if (start < 0) throw new Error(`${selector} not found`);
  const open = css.indexOf("{", start + selector.length - 1);
  const close = css.indexOf("}", open);
  const out: Record<string, string> = {};
  for (const m of css.slice(open + 1, close).matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) out[m[1]] = m[2].trim();
  return out;
}

const light = block(":root {");
const systemDark = block(':root:not([data-theme="light"]) {');
const explicitDark = block('\n[data-theme="dark"] {');

describe("tokens.css", () => {
  it("declares the two dark blocks identically", () => {
    expect(Object.keys(systemDark).length).toBeGreaterThan(40);
    expect(explicitDark).toEqual(systemDark);
  });

  it("overrides only tokens that exist in the light block", () => {
    for (const k of Object.keys(systemDark)) expect(light, k).toHaveProperty(k);
  });

  it("matches the visualisation constants used by three.js", () => {
    const norm = (v: string) => v.replace(/\s+/g, "").toLowerCase();
    for (const [key, cssVar] of Object.entries(VIZ_VARS) as [keyof typeof VIZ_VARS, string][]) {
      expect(norm(light[cssVar] ?? ""), `light ${cssVar}`).toBe(norm(VIZ_LIGHT[key]));
      expect(norm(systemDark[cssVar] ?? light[cssVar] ?? ""), `dark ${cssVar}`).toBe(norm(VIZ_DARK[key]));
    }
    HEAT_STOPS.forEach((hex, i) => expect(norm(light[`--heat-${i + 1}`])).toBe(norm(hex)));
  });

  it("keeps the spec's core palette", () => {
    expect(light["--bg"]).toBe("#FFF8F1");
    expect(systemDark["--bg"]).toBe("#150E13");
    expect(light["--accent"]).toBe("#F2602F");
    expect(light["--holo"]).toBe("#6E54F5");
    expect(light["--topbar-h"]).toBe("60px");
  });
});
