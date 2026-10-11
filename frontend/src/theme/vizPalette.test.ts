import { describe, expect, it } from "vitest";

import { HEAT_STOPS, heatColor, heatRgba, readVizPalette, VIZ_DARK, VIZ_LIGHT, VIZ_VARS } from "./vizPalette";

const rgb = (hex: string) => [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16)];

describe("heat ramp", () => {
  it("is transparent at 0 and the darkest stop at 1", () => {
    expect(heatRgba(0)[3]).toBe(0);
    expect(heatRgba(1)).toEqual([...rgb(HEAT_STOPS[3]), 1]);
    expect(heatColor(0)).toBe(`rgba(${rgb(HEAT_STOPS[0]).join(", ")}, 0)`);
    expect(heatColor(1)).toBe("rgba(217, 59, 92, 1)");
  });

  it("passes through every stop", () => {
    expect(heatRgba(0.25)).toEqual([...rgb(HEAT_STOPS[0]), 1]);
    expect(heatRgba(0.5)).toEqual([...rgb(HEAT_STOPS[1]), 1]);
    expect(heatRgba(0.75)).toEqual([...rgb(HEAT_STOPS[2]), 1]);
  });

  it("fades in over the first quarter and blends between stops", () => {
    expect(heatRgba(0.125)[3]).toBeCloseTo(0.5);
    const mid = heatRgba(0.625);
    const [a, b] = [rgb(HEAT_STOPS[1]), rgb(HEAT_STOPS[2])];
    for (let i = 0; i < 3; i++) expect(mid[i]).toBe(Math.round((a[i] + b[i]) / 2));
  });

  it("clamps out-of-range input and scales alpha", () => {
    expect(heatRgba(-3)).toEqual(heatRgba(0));
    expect(heatRgba(7)).toEqual(heatRgba(1));
    expect(heatRgba(Number.NaN)).toEqual(heatRgba(0));
    expect(heatColor(1, 0.5)).toBe("rgba(217, 59, 92, 0.5)");
    expect(heatColor(0.125, 0.5)).toBe(`rgba(${rgb(HEAT_STOPS[0]).join(", ")}, 0.25)`);
    expect(heatColor(1, 9)).toBe("rgba(217, 59, 92, 1)");
  });

  it("gets warmer (less green) as t grows", () => {
    let prevG = 256;
    for (let t = 0.25; t <= 1.0001; t += 0.05) {
      const g = heatRgba(t)[1];
      expect(g).toBeLessThanOrEqual(prevG);
      prevG = g;
    }
  });
});

describe("readVizPalette", () => {
  it("reads every themed colour through the CSS variable names", () => {
    const seen: string[] = [];
    const p = readVizPalette((name) => {
      seen.push(name);
      return name === "--viz-sel" ? "  #123456 " : "";
    });
    expect(seen.sort()).toEqual(Object.values(VIZ_VARS).sort());
    expect(p.sel).toBe("#123456");
    expect(p.camera).toBe(VIZ_LIGHT.camera);
  });

  it("falls back to the constants of the requested theme", () => {
    const dark = readVizPalette(() => "", "dark");
    expect(dark.sel).toBe(VIZ_DARK.sel);
    expect(dark.planBg).toBe(VIZ_DARK.planBg);
    expect(dark.routes).toEqual([VIZ_DARK.flow, VIZ_DARK.exit, VIZ_DARK.guide, VIZ_DARK.avatarCustomer]);
    expect(dark.diff.removed).toBe("#D83A48");
    expect(dark.lights.sky).toBe("#FFF4EA");
  });

  it("works without a DOM", () => {
    expect(readVizPalette().sel).toBe(VIZ_LIGHT.sel);
  });
});
