import { describe, expect, it } from "vitest";

import type { Vec2 } from "../api/types";
import {
  applyH, clipPolygonToRect, coverageFromHomography, estimateCameraPose, fitCalibration, fitFeedback, fitHomography,
  invert3, mul3, type Mat3,
} from "./geometry";

// A synthetic CCTV camera: 1280×720, f = 900 px, hanging at (2, -1) 2.8 m high, looking at (5, 4) on the floor.
const W = 1280, HGT = 720, F = 900;
const C = [2, -1, 2.8];
const target = [5, 4, 0];

function unit(v: number[]) {
  const n = Math.hypot(...v);
  return v.map((x) => x / n);
}
const cross = (a: number[], b: number[]) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const zc = unit(target.map((x, i) => x - C[i]));
const xc = unit(cross(zc, [0, 0, 1]));
const yc = cross(zc, xc);
const R = [xc, yc, zc]; // world → camera rows (OpenCV axes: x right, y down, z forward)
const t = R.map((row) => -(row[0] * C[0] + row[1] * C[1] + row[2] * C[2]));
const K: Mat3 = [[F, 0, W / 2], [0, F, HGT / 2], [0, 0, 1]];
const G = mul3(K, [[R[0][0], R[0][1], t[0]], [R[1][0], R[1][1], t[1]], [R[2][0], R[2][1], t[2]]]); // floor → image
const H_TRUE = (() => {
  const h = invert3(G)!;
  return h.map((r) => r.map((x) => x / h[2][2]));
})();

const project = (p: Vec2): Vec2 => applyH(G, p)!;
const FLOOR: Vec2[] = [[3, 1], [6, 1.5], [6.5, 5], [3.5, 6], [4.5, 3], [5.5, 2.5], [3.2, 3.8], [6, 3.2]];
const IMG = FLOOR.map(project);

describe("homography fit", () => {
  it("maps the synthetic camera's pixels back to the floor", () => {
    for (const p of FLOOR) {
      const q = applyH(H_TRUE, project(p))!;
      expect(q[0]).toBeCloseTo(p[0], 6);
      expect(q[1]).toBeCloseTo(p[1], 6);
    }
  });

  it("recovers the homography from 4 and from 8 pairs", () => {
    for (const n of [4, 8]) {
      const H = fitHomography(IMG.slice(0, n), FLOOR.slice(0, n))!;
      expect(H).not.toBeNull();
      for (const [u, v] of [[100, 700], [640, 400], [1200, 650]] as Vec2[]) {
        const a = applyH(H, [u, v])!, b = applyH(H_TRUE, [u, v])!;
        expect(Math.hypot(a[0] - b[0], a[1] - b[1])).toBeLessThan(1e-6);
      }
    }
  });

  it("rejects collinear points", () => {
    const line: Vec2[] = [[0, 0], [1, 1], [2, 2], [3, 3]];
    expect(fitHomography(line, FLOOR.slice(0, 4))).toBeNull();
    expect(fitCalibration(line, FLOOR.slice(0, 4)).quality).toBe("invalid");
  });
});

describe("calibration feedback", () => {
  it("grades 4 pairs as exact and needs 4 pairs to start", () => {
    expect(fitCalibration(IMG.slice(0, 3), FLOOR.slice(0, 3)).quality).toBe("incomplete");
    const fit = fitCalibration(IMG.slice(0, 4), FLOOR.slice(0, 4));
    expect(fit.quality).toBe("exact");
    expect(fit.rms).toBeLessThan(1e-6);
    expect(fitFeedback(fit).text).toMatch(/add a 5th/);
  });

  it("measures a few centimetres of clicking noise as a great fit", () => {
    const noisy = FLOOR.map(([x, y], i) => [x + 0.03 * Math.sin(i * 1.7), y + 0.03 * Math.cos(i * 2.3)] as Vec2);
    const fit = fitCalibration(IMG, noisy);
    expect(fit.quality).toBe("good");
    expect(fit.rms!).toBeGreaterThan(0.005);
    expect(fit.rms!).toBeLessThan(0.05);
    expect(fit.outliers).toEqual([]);
    expect(fitFeedback(fit).text).toMatch(/^Great fit · \d+ cm$/);
  });

  it("finds the one mis-clicked pair like the server's RANSAC", () => {
    const floor = FLOOR.map((p, i) => (i === 5 ? [p[0] + 1.2, p[1] - 0.8] as Vec2 : p));
    const fit = fitCalibration(IMG, floor);
    expect(fit.outliers).toEqual([5]);
    expect(fit.quality).toBe("good");
    expect(fit.errors[5]!).toBeGreaterThan(1);
  });

  it("never calls swapped points a great fit (5 pairs, no RANSAC yet)", () => {
    const grades = [[0, 1], [0, 2], [0, 3], [1, 2], [1, 3], [2, 4]].map(([a, b]) => {
      const floor = FLOOR.slice(0, 5).map((p) => [...p] as Vec2);
      [floor[a], floor[b]] = [floor[b], floor[a]];
      return fitCalibration(IMG.slice(0, 5), floor);
    });
    expect(grades.every((f) => f.quality !== "good")).toBe(true);
    const poor = grades.filter((f) => f.quality === "poor");
    expect(poor.length).toBeGreaterThanOrEqual(5);
    expect(poor.some((f) => f.folded)).toBe(true);
    for (const f of poor) expect(fitFeedback(f).text).toMatch(/check the point order/);
  });
});

describe("coverage and camera pose", () => {
  it("projects the view onto the floor, near edge first", () => {
    const poly = coverageFromHomography(H_TRUE, W, HGT)!;
    expect(poly).toHaveLength(4);
    const near = applyH(H_TRUE, [W / 2, HGT])!;
    const nearMid: Vec2 = [(poly[0][0] + poly[1][0]) / 2, (poly[0][1] + poly[1][1]) / 2];
    expect(Math.hypot(nearMid[0] - near[0], nearMid[1] - near[1])).toBeLessThan(1e-6);
    // the far edge is further from the camera than the near edge, and within 30 m of it
    const dist = (p: Vec2) => Math.hypot(p[0] - C[0], p[1] - C[1]);
    expect(dist(poly[2])).toBeGreaterThan(dist(poly[1]));
    expect(Math.hypot(poly[2][0] - near[0], poly[2][1] - near[1])).toBeLessThanOrEqual(30.5);
  });

  it("clips the view to the plan", () => {
    const poly = coverageFromHomography(H_TRUE, W, HGT, { bounds: [0, 0, 8, 7] })!;
    for (const [x, y] of poly) {
      expect(x).toBeGreaterThanOrEqual(-1e-9);
      expect(x).toBeLessThanOrEqual(8 + 1e-9);
      expect(y).toBeGreaterThanOrEqual(-1e-9);
      expect(y).toBeLessThanOrEqual(7 + 1e-9);
    }
  });

  it("finds where the camera hangs and how high", () => {
    const pose = estimateCameraPose(H_TRUE, W, HGT)!;
    expect(pose.method).toBe("pinhole");
    expect(pose.position[0]).toBeCloseTo(C[0], 3);
    expect(pose.position[1]).toBeCloseTo(C[1], 3);
    expect(pose.height!).toBeCloseTo(C[2], 3);
    const tgt = pose.target!;
    // the image centre looks towards the target point
    const dir = unit([tgt[0] - C[0], tgt[1] - C[1]]), want = unit([target[0] - C[0], target[1] - C[1]]);
    expect(dir[0] * want[0] + dir[1] * want[1]).toBeGreaterThan(0.999);
  });

  it("falls back to a point behind the near edge for an implausible camera", () => {
    // a pure scaling "homography" (top-down map photo): no plausible pinhole camera
    const H: Mat3 = [[0.01, 0, 0], [0, -0.01, 7.2], [0, 0, 1]];
    const pose = estimateCameraPose(H, W, HGT)!;
    expect(pose.method).toBe("edge");
    const near = applyH(H, [W / 2, HGT])!;
    expect(pose.position[1]).toBeLessThan(near[1]);
  });
});

describe("clipPolygonToRect", () => {
  it("cuts a square down to the rectangle", () => {
    const out = clipPolygonToRect([[-1, -1], [2, -1], [2, 2], [-1, 2]], [0, 0, 1, 1]);
    const xs = out.map((p) => p[0]), ys = out.map((p) => p[1]);
    expect(Math.min(...xs)).toBe(0);
    expect(Math.max(...xs)).toBe(1);
    expect(Math.min(...ys)).toBe(0);
    expect(Math.max(...ys)).toBe(1);
    expect(clipPolygonToRect([[5, 5], [6, 5], [6, 6]], [0, 0, 1, 1])).toEqual([]);
  });
});
