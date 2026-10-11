import { describe, expect, it } from "vitest";

import type { HistogramChartData, PlanData, TrajectoryData } from "../api/lab";
import {
  atLeast, bounds, boxCorners, fitBox, histogramShape, meterLabel, niceStep, openingEnds, planShape, ticks, trajectoryShape,
} from "./geometry";

describe("fitting", () => {
  it("fits a box with equal aspect, centred, with +y up", () => {
    const b = { minX: 0, minY: 0, maxX: 4, maxY: 2 };
    const f = fitBox(b, 220, 220, 10);
    expect(f.scale).toBe(50); // limited by the width: 200 / 4
    expect(f.x(0)).toBe(10);
    expect(f.x(4)).toBe(210);
    expect(f.y(2)).toBe(60); // top edge: (200 - 100) / 2 + 10
    expect(f.y(0)).toBe(160); // +y up: the minimum is at the bottom
  });

  it("measures and grows boxes", () => {
    expect(bounds([[1, 2], [3, -1], [Number.NaN, 5]])).toEqual({ minX: 1, minY: -1, maxX: 3, maxY: 2 });
    expect(bounds([])).toBeNull();
    expect(atLeast({ minX: 0, minY: 0, maxX: 0.2, maxY: 3 }, 1)).toEqual({ minX: -0.4, minY: 0, maxX: 0.6000000000000001, maxY: 3 });
  });

  it("picks nice ticks", () => {
    expect(niceStep(10, 5)).toBe(2);
    expect(niceStep(2.74, 6)).toBe(0.5);
    expect(niceStep(0, 5)).toBe(1);
    expect(ticks(-0.12, 2.9, 0.5)).toEqual([0, 0.5, 1, 1.5, 2, 2.5]);
    expect(ticks(1, 0, 1)).toEqual([]);
    expect(meterLabel(0)).toBe("0 m");
    expect(meterLabel(1.5)).toBe("1.5 m");
    expect(meterLabel(2)).toBe("2 m");
  });
});

describe("camera path", () => {
  const cams = Array.from({ length: 12 }, (_, i) => {
    const a = (i / 12) * Math.PI * 2;
    return { i, p: [3 + Math.cos(a) * 2, 2 + Math.sin(a), 1.4] as [number, number, number], d: [-Math.sin(a), Math.cos(a), 0] as [number, number, number] };
  });
  const traj: TrajectoryData = { cameras: [...cams].reverse(), frame: "plan", units: "m" };

  it("orders cameras by index and draws one segment between neighbours", () => {
    const s = trajectoryShape(traj, 400, 300);
    expect(s.count).toBe(12);
    expect(s.segments).toHaveLength(11);
    expect(s.dots[0].t).toBe(0);
    expect(s.dots.at(-1)!.t).toBe(1);
    expect(s.start).toEqual({ x: s.dots[0].x, y: s.dots[0].y });
    expect(s.end).toEqual({ x: s.dots[11].x, y: s.dots[11].y });
    // camera 3 is at the top of the loop (+y up), so it is drawn above camera 0
    expect(s.dots[3].y).toBeLessThan(s.dots[0].y);
    expect(s.pathLength).toBeGreaterThan(8);
    expect(s.pathLength).toBeLessThan(10);
  });

  it("adds heading arrows, a metre grid and a scale bar for metric paths", () => {
    const s = trajectoryShape(traj, 400, 300, { maxArrows: 4 });
    expect(s.arrows.length).toBeGreaterThan(0);
    expect(s.arrows.length).toBeLessThanOrEqual(4);
    expect(s.grid.x.length).toBeGreaterThan(2);
    expect(s.scaleBar?.label).toMatch(/ m$/);
    const relative = trajectoryShape({ ...traj, units: "relative" }, 400, 300);
    expect(relative.grid.x).toHaveLength(0);
    expect(relative.scaleBar).toBeNull();
  });

  it("skips headings for cameras looking straight down and copes with tiny or empty paths", () => {
    const down = trajectoryShape({ cameras: [{ p: [0, 0, 1], d: [0, 0, -1] }, { p: [0.01, 0, 1], d: [0, 0.1, -0.99] }] }, 200, 200);
    expect(down.arrows).toHaveLength(0);
    expect(down.segments).toHaveLength(1);
    const empty = trajectoryShape({ cameras: [] }, 200, 200);
    expect(empty.start).toBeNull();
    expect(empty.segments).toHaveLength(0);
  });

  it("draws the room outline behind the path", () => {
    const s = trajectoryShape(traj, 400, 300, { outline: [[0, 0], [6, 0], [6, 4], [0, 4]] });
    expect(s.outline).toMatch(/^M[\d.]+,[\d.]+L.*Z$/);
  });
});

describe("height histogram", () => {
  const chart: HistogramChartData = {
    type: "histogram", bin_m: 0.02, origin_m: -0.12, values: [0, 0, 0, 0, 0, 27797, 27789, 5, 1, 0, 0, 0, 2639, 0, 0, 14650],
    marks: { floor: 0, ceiling: 0.2 },
  };

  it("puts the floor below the ceiling and the camera between", () => {
    const s = histogramShape(chart, 320, 260, { cameraHeight: 0.1 });
    const y = Object.fromEntries(s.marks.map((m) => [m.key, m.y]));
    expect(y.floor).toBeGreaterThan(y.camera);
    expect(y.camera).toBeGreaterThan(y.ceiling);
    expect(s.max).toBe(27797);
    expect(s.area.startsWith(`M${s.plot.left},`)).toBe(true);
    expect(s.area.endsWith("Z")).toBe(true);
  });

  it("scales counts by the square root so the floor peak reaches the right edge", () => {
    const s = histogramShape(chart, 320, 260);
    const xs = s.line.match(/L?([\d.]+),/g)!.map((p) => Number(p.replace(/[L,]/g, "")));
    expect(Math.max(...xs)).toBeCloseTo(s.plot.right, 0);
    const pl = s.plot.left;
    const width = s.plot.right - pl;
    // a 2,639-point table top shows at about sqrt(2639 / 27797) ≈ 31 % of the width
    expect(xs.some((x) => Math.abs((x - pl) / width - Math.sqrt(2639 / 27797)) < 0.01)).toBe(true);
  });

  it("handles an empty chart", () => {
    const s = histogramShape({ ...chart, values: [], marks: { floor: 0, ceiling: null } }, 300, 200);
    expect(s.area).toBe("");
    expect(s.marks.map((m) => m.key)).toEqual(["floor"]);
  });
});

describe("floor plan", () => {
  const plan: PlanData = {
    outline: [[0, 0], [6, 0], [6, 4], [0, 4]],
    walls: [
      { id: "s", a: [0, -0.075], b: [6, -0.075], thickness: 0.15 },
      { id: "e", a: [6.075, 0], b: [6.075, 4], thickness: 0.15 },
    ],
    openings: [
      { kind: "door", wall_id: "s", offset: 1.5, width: 1, a: null, b: null },
      { kind: "window", wall_id: "e", offset: 2, width: 1.2, a: [6.075, 1.4], b: [6.075, 2.6] },
      { kind: "opening", wall_id: "missing", offset: 1, width: 1 },
    ],
    columns: [{ center: [3, 2] }],
    cameras: [[1, 1], [2, 2], [3, 1]],
  };

  it("computes opening ends from the wall when they are not stored", () => {
    expect(openingEnds(plan.openings[0], plan.walls[0])).toEqual([[1, -0.075], [2, -0.075]]);
    expect(openingEnds(plan.openings[1], undefined)).toEqual([[6.075, 1.4], [6.075, 2.6]]);
    expect(openingEnds(plan.openings[2], undefined)).toBeNull();
  });

  it("draws walls, openings, columns, the camera path and dimensions", () => {
    const s = planShape(plan, 500, 400);
    expect(s.walls).toHaveLength(2);
    expect(s.openings.map((o) => o.kind)).toEqual(["door", "window"]);
    expect(s.columns).toHaveLength(1);
    expect(s.cameras?.split(" ")).toHaveLength(3);
    expect(s.dims.w?.value).toBe(6);
    expect(s.dims.d?.value).toBe(4);
    expect(s.counts).toEqual({ walls: 2, doors: 1, windows: 1, openings: 1 });
    // the width label sits below the outline, outside the wall
    expect(s.dims.w!.y).toBeGreaterThan(Number(s.outline!.match(/L[\d.]+,([\d.]+)L/)![1]));
  });

  it("places detected objects as oriented boxes", () => {
    const corners = boxCorners(0, 0, 2, 1, Math.PI / 2);
    expect(corners[0][0]).toBeCloseTo(0.5, 6);
    expect(corners[0][1]).toBeCloseTo(-1, 6);
    const s = planShape(plan, 500, 400, { objects: [{ key: "d", category: "desk", label: "Desk", center: [2, 2], size: [1.6, 0.8, 0.74], rotation: 0 }] });
    expect(s.objects).toHaveLength(1);
    expect(s.objects[0].points.split(" ")).toHaveLength(4);
    expect(s.objects[0].label).toBe("Desk");
  });
});
