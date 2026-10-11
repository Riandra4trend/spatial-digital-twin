import { describe, expect, it } from "vitest";

import { pointStyle, robustBounds } from "./cloudMath";

describe("robustBounds", () => {
  it("ignores a few far-away stray points", () => {
    const pts: number[] = [];
    for (let i = 0; i < 1000; i++) pts.push((i % 10) * 0.5, Math.floor(i / 100) * 0.4, (i % 7) * 0.4);
    pts.push(0, 21.7, 0, 9.9, -0.4, 5.8); // two strays, like a real sparse SfM cloud
    const b = robustBounds(pts)!;
    expect(b.min).toEqual([0, 0, 0]);
    expect(b.max[0]).toBe(4.5);
    expect(b.max[1]).toBeLessThan(4); // not 21.7
    expect(b.max[2]).toBeLessThan(2.5); // not 5.8
  });

  it("uses every point of a tiny cloud and skips invalid ones", () => {
    expect(robustBounds([1, 2, 3, -1, 5, 0, Number.NaN, 0, 0])).toEqual({ min: [-1, 2, 0], max: [1, 5, 3] });
    expect(robustBounds([])).toBeNull();
  });

  it("samples large clouds", () => {
    const n = 200_000;
    const pts = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) pts.set([(i % 1000) / 100, (i % 500) / 100, (i % 300) / 100], i * 3);
    const b = robustBounds(pts, 0, 1, 5_000)!;
    expect(b.min[0]).toBeGreaterThanOrEqual(0);
    expect(b.max[0]).toBeLessThanOrEqual(9.99);
    expect(b.max[0]).toBeGreaterThan(9.5);
  });
});

describe("pointStyle", () => {
  const room = { min: [0, 0, 0] as [number, number, number], max: [6, 2.6, 5] as [number, number, number] };
  it("draws sparse clouds with screen-sized points and dense ones at about the neighbour spacing", () => {
    expect(pointStyle(1_618, room)).toEqual({ attenuate: false, size: 4.5 });
    expect(pointStyle(20_000, room)).toEqual({ attenuate: false, size: 3 });
    const dense = pointStyle(150_000, room);
    expect(dense.attenuate).toBe(true);
    expect(dense.size).toBeGreaterThan(0.02);
    expect(dense.size).toBeLessThan(0.06);
    // 5 M points over ~117 m² of surfaces: about 4.8 mm apart, drawn at 1.6 × that
    expect(pointStyle(5_000_000, room).size).toBeCloseTo(Math.sqrt(117.2 / 5_000_000) * 1.6, 6);
    expect(pointStyle(500_000_000, room).size).toBe(0.004); // never smaller than 4 mm
    expect(pointStyle(150_000, null)).toEqual({ attenuate: false, size: 3 });
  });
});
