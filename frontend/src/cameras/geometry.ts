// Camera ↔ floor geometry for the calibration wizard and the plan: a homography fit that runs in the browser while
// points are being clicked (live RMS feedback), the camera's field of view on the floor (the same rule as the
// server's coverage polygon in backend/app/api/cameras.py) and an estimate of where the camera hangs.
// Homographies map image pixels (x right, y down) to plan metres (x right, y up), like `camera.calibration.homography`.
import type { Vec2 } from "../api/types";

export type Mat3 = number[][];

/** Floor point of an image point, or null on/behind the horizon (or for non-finite input). */
export function applyH(H: Mat3, p: Vec2): Vec2 | null {
  const w = H[2][0] * p[0] + H[2][1] * p[1] + H[2][2];
  if (!Number.isFinite(w) || Math.abs(w) < 1e-12) return null;
  const x = (H[0][0] * p[0] + H[0][1] * p[1] + H[0][2]) / w;
  const y = (H[1][0] * p[0] + H[1][1] * p[1] + H[1][2]) / w;
  return Number.isFinite(x) && Number.isFinite(y) ? [x, y] : null;
}

/** The projective denominator of an image point (its sign tells which side of the horizon the point is on). */
export const hDenom = (H: Mat3, p: Vec2): number => H[2][0] * p[0] + H[2][1] * p[1] + H[2][2];

export function mul3(A: Mat3, B: Mat3): Mat3 {
  return A.map((row) => [0, 1, 2].map((j) => row[0] * B[0][j] + row[1] * B[1][j] + row[2] * B[2][j]));
}

export function invert3(m: Mat3): Mat3 | null {
  const [[a, b, c], [d, e, f], [g, h, i]] = m;
  const A = e * i - f * h, B = -(d * i - f * g), C = d * h - e * g;
  const det = a * A + b * B + c * C;
  if (!Number.isFinite(det) || Math.abs(det) < 1e-18) return null;
  const k = 1 / det;
  return [
    [A * k, -(b * i - c * h) * k, (b * f - c * e) * k],
    [B * k, (a * i - c * g) * k, -(a * f - c * d) * k],
    [C * k, -(a * h - b * g) * k, (a * e - b * d) * k],
  ];
}

/** Hartley normalisation: centroid to the origin, mean distance √2. */
function normaliser(pts: Vec2[]): Mat3 {
  const n = pts.length;
  const cx = pts.reduce((s, p) => s + p[0], 0) / n;
  const cy = pts.reduce((s, p) => s + p[1], 0) / n;
  const d = pts.reduce((s, p) => s + Math.hypot(p[0] - cx, p[1] - cy), 0) / n || 1;
  const s = Math.SQRT2 / d;
  return [[s, 0, -s * cx], [0, s, -s * cy], [0, 0, 1]];
}

/** Eigenvector of the smallest eigenvalue of a symmetric matrix (cyclic Jacobi rotations). */
function smallestEigenvector(S: number[][]): number[] {
  const n = S.length;
  const a = S.map((r) => [...r]);
  const v: number[][] = Array.from({ length: n }, (_, i) => Array.from({ length: n }, (_, j) => (i === j ? 1 : 0)));
  for (let sweep = 0; sweep < 60; sweep++) {
    let off = 0;
    for (let p = 0; p < n; p++) for (let q = p + 1; q < n; q++) off += a[p][q] * a[p][q];
    if (off < 1e-22) break;
    for (let p = 0; p < n; p++) {
      for (let q = p + 1; q < n; q++) {
        if (Math.abs(a[p][q]) < 1e-300) continue;
        const theta = (a[q][q] - a[p][p]) / (2 * a[p][q]);
        const t = Math.sign(theta || 1) / (Math.abs(theta) + Math.sqrt(theta * theta + 1));
        const c = 1 / Math.sqrt(t * t + 1);
        const s = t * c;
        for (let k = 0; k < n; k++) {
          const akp = a[k][p], akq = a[k][q];
          a[k][p] = c * akp - s * akq;
          a[k][q] = s * akp + c * akq;
        }
        for (let k = 0; k < n; k++) {
          const apk = a[p][k], aqk = a[q][k];
          a[p][k] = c * apk - s * aqk;
          a[q][k] = s * apk + c * aqk;
        }
        for (let k = 0; k < n; k++) {
          const vkp = v[k][p], vkq = v[k][q];
          v[k][p] = c * vkp - s * vkq;
          v[k][q] = s * vkp + c * vkq;
        }
      }
    }
  }
  let best = 0;
  for (let i = 1; i < n; i++) if (a[i][i] < a[best][best]) best = i;
  return v.map((row) => row[best]);
}

/** Twice the signed area of a polygon (positive = counter-clockwise in a y-up frame). */
function area2(poly: Vec2[]): number {
  let s = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x0, y0] = poly[i];
    const [x1, y1] = poly[(i + 1) % poly.length];
    s += x0 * y1 - x1 * y0;
  }
  return s;
}

/** True when the points are (nearly) on one line, relative to their spread. */
export function nearlyCollinear(pts: Vec2[]): boolean {
  if (pts.length < 3) return true;
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  const span = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys));
  if (!(span > 0)) return true;
  // largest triangle area from the points versus the span²
  let best = 0;
  for (let i = 0; i < pts.length; i++) for (let j = i + 1; j < pts.length; j++) for (let k = j + 1; k < pts.length; k++) {
    best = Math.max(best, Math.abs(area2([pts[i], pts[j], pts[k]])));
  }
  return best < 0.004 * span * span;
}

/**
 * Normalised DLT homography from `src` to `dst` (≥ 4 pairs; least squares beyond 4). Null when the points are
 * degenerate (collinear, duplicated) or the fit is not finite. The result has H[2][2] = 1 when possible.
 */
export function fitHomography(src: Vec2[], dst: Vec2[]): Mat3 | null {
  const n = Math.min(src.length, dst.length);
  if (n < 4 || nearlyCollinear(src.slice(0, n)) || nearlyCollinear(dst.slice(0, n))) return null;
  const Ts = normaliser(src.slice(0, n));
  const Td = normaliser(dst.slice(0, n));
  const AtA = Array.from({ length: 9 }, () => new Array<number>(9).fill(0));
  const addRow = (r: number[]) => {
    for (let i = 0; i < 9; i++) {
      if (r[i] === 0) continue;
      for (let j = 0; j < 9; j++) AtA[i][j] += r[i] * r[j];
    }
  };
  for (let k = 0; k < n; k++) {
    const x = Ts[0][0] * src[k][0] + Ts[0][2], y = Ts[1][1] * src[k][1] + Ts[1][2];
    const u = Td[0][0] * dst[k][0] + Td[0][2], v = Td[1][1] * dst[k][1] + Td[1][2];
    addRow([x, y, 1, 0, 0, 0, -u * x, -u * y, -u]);
    addRow([0, 0, 0, x, y, 1, -v * x, -v * y, -v]);
  }
  const h = smallestEigenvector(AtA);
  const Hn: Mat3 = [[h[0], h[1], h[2]], [h[3], h[4], h[5]], [h[6], h[7], h[8]]];
  const TdInv = invert3(Td);
  if (!TdInv) return null;
  const H = mul3(mul3(TdInv, Hn), Ts);
  const k = Math.abs(H[2][2]) > 1e-12 ? H[2][2] : Math.hypot(...H.flat());
  const out = H.map((row) => row.map((x) => x / k));
  return out.flat().every(Number.isFinite) ? out : null;
}

export type FitQuality = "incomplete" | "invalid" | "exact" | "good" | "fair" | "poor";

export interface CalibrationFit {
  quality: FitQuality;
  /** Image → floor homography (null when incomplete or invalid). */
  H: Mat3 | null;
  /** RMS of the floor error over the inliers, metres (0 for exactly 4 points). */
  rms: number | null;
  /** Largest floor error over all pairs, metres. */
  max: number | null;
  /** Per-pair floor error, metres (null where the point falls on the horizon). */
  errors: (number | null)[];
  /** Indices of pairs that do not fit the others (ignored by the server's RANSAC from 6 pairs on). */
  outliers: number[];
  /** The point order is inconsistent: some pairs fold over the horizon (the mapping is impossible for a camera). */
  folded: boolean;
  pairs: number;
}

/** RANSAC inlier threshold of the server (backend/app/live/homography.py), metres. */
export const RANSAC_THRESHOLD_M = 0.25;

function floorErrors(H: Mat3, img: Vec2[], floor: Vec2[]): (number | null)[] {
  return img.map((p, i) => {
    const q = applyH(H, p);
    return q ? Math.hypot(q[0] - floor[i][0], q[1] - floor[i][1]) : null;
  });
}

/** Deterministic pseudo-random generator (mulberry32), so the same clicks always give the same feedback. */
function rng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function quadruples(n: number, max: number): number[][] {
  const all: number[][] = [];
  const total = (n * (n - 1) * (n - 2) * (n - 3)) / 24;
  if (total <= max) {
    for (let a = 0; a < n; a++) for (let b = a + 1; b < n; b++) for (let c = b + 1; c < n; c++) for (let d = c + 1; d < n; d++) all.push([a, b, c, d]);
    return all;
  }
  const rand = rng(n * 7919);
  while (all.length < max) {
    const s = new Set<number>();
    while (s.size < 4) s.add(Math.floor(rand() * n));
    all.push([...s]);
  }
  return all;
}

/**
 * Fits image ↔ floor pairs the way the server will (least squares; RANSAC with a 0.25 m threshold from 6 pairs on)
 * and grades it like the server: good < 0.15 m RMS, fair < 0.4 m, else poor. Exactly 4 pairs always fit exactly,
 * so they are graded "exact" (no accuracy information yet).
 */
export function fitCalibration(img: Vec2[], floor: Vec2[]): CalibrationFit {
  const n = Math.min(img.length, floor.length);
  const base: CalibrationFit = { quality: "incomplete", H: null, rms: null, max: null, errors: [], outliers: [], folded: false, pairs: n };
  if (n < 4) return base;
  const src = img.slice(0, n), dst = floor.slice(0, n);
  let H = fitHomography(src, dst);
  if (!H) return { ...base, quality: "invalid" };
  let inliers = src.map((_, i) => i);
  if (n >= 6) {
    let best: number[] = [];
    for (const q of quadruples(n, 400)) {
      const h = fitHomography(q.map((i) => src[i]), q.map((i) => dst[i]));
      if (!h) continue;
      const errs = floorErrors(h, src, dst);
      const ins = errs.flatMap((e, i) => (e !== null && e < RANSAC_THRESHOLD_M ? [i] : []));
      if (ins.length > best.length) best = ins;
      if (best.length === n) break;
    }
    if (best.length >= 4 && best.length < n) {
      const refit = fitHomography(best.map((i) => src[i]), best.map((i) => dst[i]));
      if (refit) {
        H = refit;
        inliers = best;
      }
    }
  }
  const errors = floorErrors(H, src, dst);
  // every clicked floor point is in front of a real camera: all on the same side of the horizon
  const signs = inliers.map((i) => Math.sign(hDenom(H!, src[i])));
  const folded = signs.some((s) => s !== signs[0] || s === 0);
  const inlierSet = new Set(inliers);
  const outliers = src.map((_, i) => i).filter((i) => !inlierSet.has(i));
  const inErr = inliers.map((i) => errors[i]);
  if (folded || inErr.some((e) => e === null)) {
    return { ...base, quality: "poor", H, errors, outliers, folded: true, rms: null, max: null };
  }
  const rms = Math.sqrt(inErr.reduce<number>((sum, e) => sum + (e ?? 0) ** 2, 0) / inErr.length);
  const max = Math.max(...errors.map((e) => e ?? Infinity));
  const quality: FitQuality = n === 4 ? "exact" : rms < 0.15 ? "good" : rms < 0.4 ? "fair" : "poor";
  return { quality, H, rms, max, errors, outliers, folded: false, pairs: n };
}

const cm = (m: number) => `${Math.max(0, Math.round(m * 100))} cm`;

/** Friendly feedback for the calibration wizard, e.g. "Great fit · 8 cm" / "Off · 64 cm — check the point order". */
export function fitFeedback(fit: CalibrationFit): { tone: "ok" | "warn" | "err" | "holo" | "default"; text: string } {
  switch (fit.quality) {
    case "incomplete":
      return { tone: "default", text: `${fit.pairs} of 4 point pairs` };
    case "invalid":
      return { tone: "err", text: "These points are on one line — spread them over the floor" };
    case "exact":
      return { tone: "holo", text: "4 points fit exactly — add a 5th to check the accuracy" };
    case "good":
      return { tone: "ok", text: `Great fit · ${cm(fit.rms ?? 0)}` };
    case "fair":
      return { tone: "warn", text: `OK · ${cm(fit.rms ?? 0)}` };
    default:
      return { tone: "err", text: fit.rms === null ? "Off — check the point order" : `Off · ${cm(fit.rms)} — check the point order` };
  }
}

// ------------------------------------------------------------------------------------------- coverage on the floor
/** Clips a polygon to an axis-aligned rectangle [x0, y0, x1, y1] (Sutherland–Hodgman). */
export function clipPolygonToRect(poly: Vec2[], rect: [number, number, number, number]): Vec2[] {
  const [x0, y0, x1, y1] = rect;
  const edges: [(p: Vec2) => boolean, (a: Vec2, b: Vec2) => Vec2][] = [
    [(p) => p[0] >= x0, (a, b) => [x0, a[1] + ((b[1] - a[1]) * (x0 - a[0])) / (b[0] - a[0])]],
    [(p) => p[0] <= x1, (a, b) => [x1, a[1] + ((b[1] - a[1]) * (x1 - a[0])) / (b[0] - a[0])]],
    [(p) => p[1] >= y0, (a, b) => [a[0] + ((b[0] - a[0]) * (y0 - a[1])) / (b[1] - a[1]), y0]],
    [(p) => p[1] <= y1, (a, b) => [a[0] + ((b[0] - a[0]) * (y1 - a[1])) / (b[1] - a[1]), y1]],
  ];
  let out = poly;
  for (const [inside, cut] of edges) {
    const input = out;
    out = [];
    for (let i = 0; i < input.length; i++) {
      const cur = input[i];
      const prev = input[(i + input.length - 1) % input.length];
      if (inside(cur)) {
        if (!inside(prev)) out.push(cut(prev, cur));
        out.push(cur);
      } else if (inside(prev)) {
        out.push(cut(prev, cur));
      }
    }
    if (!out.length) return [];
  }
  return out;
}

/**
 * The camera's field of view on the floor: the image from its bottom edge up to where the floor is still in front of
 * the camera and within `maxDistance` metres (as on the server), optionally clipped to the plan `bounds`.
 */
export function coverageFromHomography(H: Mat3, width: number, height: number, opts: {
  maxDistance?: number; bounds?: [number, number, number, number] | null;
} = {}): Vec2[] | null {
  const maxD = opts.maxDistance ?? 30;
  const w = width, h = height;
  const sign = Math.sign(hDenom(H, [w / 2, h]));
  const base = applyH(H, [w / 2, h]);
  if (!sign || !base) return null;
  let top = h;
  for (let k = 1; k <= 64; k++) {
    const v = h - (h * k) / 64;
    const edge = [applyH(H, [0, v]), applyH(H, [w, v])];
    if ([0, w].some((u) => Math.sign(hDenom(H, [u, v])) !== sign || Math.abs(hDenom(H, [u, v])) < 1e-9)) break;
    if (edge.some((q) => !q || Math.hypot(q[0] - base[0], q[1] - base[1]) > maxD)) break;
    top = v;
  }
  if (top >= h) return null;
  const corners = ([[0, h], [w, h], [w, top], [0, top]] as Vec2[]).map((p) => applyH(H, p));
  if (corners.some((c) => !c)) return null;
  let poly = corners as Vec2[];
  if (opts.bounds) poly = clipPolygonToRect(poly, opts.bounds);
  return poly.length >= 3 ? poly : null;
}

// ------------------------------------------------------------------------------------------- where the camera is
export interface CameraPose {
  /** Floor position of the camera (plan metres). */
  position: Vec2;
  /** Height above the floor, metres (null for the fallback estimate). */
  height: number | null;
  /** Floor point the camera looks at (centre of the image). */
  target: Vec2 | null;
  /** "pinhole": recovered from the homography; "edge": placed just behind the near edge of the view. */
  method: "pinhole" | "edge";
}

/**
 * Where a calibrated camera hangs, from its image → floor homography: a pinhole camera with square pixels and the
 * principal point at the image centre is recovered when that is consistent (focal length, height and distance all
 * plausible); otherwise the camera is placed a little behind the bottom edge of its view.
 */
export function estimateCameraPose(H: Mat3, width: number, height: number): CameraPose | null {
  const near = applyH(H, [width / 2, height]);
  const mid = applyH(H, [width / 2, height * 0.55]);
  const target = applyH(H, [width / 2, height / 2]);
  const G = invert3(H); // floor → image ∝ K [r1 r2 t]
  if (G) {
    const cx = width / 2, cy = height / 2;
    const col = (j: number) => [G[0][j], G[1][j], G[2][j]];
    const [g1, g2, g3] = [col(0), col(1), col(2)];
    const d = (g: number[]) => [g[0] - cx * g[2], g[1] - cy * g[2]];
    const [d1, d2] = [d(g1), d(g2)];
    const est: number[] = [];
    if (Math.abs(g1[2] * g2[2]) > 1e-15) est.push(-(d1[0] * d2[0] + d1[1] * d2[1]) / (g1[2] * g2[2]));
    if (Math.abs(g1[2] ** 2 - g2[2] ** 2) > 1e-15) est.push((d2[0] ** 2 + d2[1] ** 2 - d1[0] ** 2 - d1[1] ** 2) / (g1[2] ** 2 - g2[2] ** 2));
    const f2 = est.filter((v) => v > 0);
    const f = f2.length ? Math.sqrt(f2[0]) : NaN;
    if (near && f > 0.2 * width && f < 6 * width) {
      const kinv = (g: number[]) => [(g[0] - cx * g[2]) / f, (g[1] - cy * g[2]) / f, g[2]];
      const a = kinv(g1), b = kinv(g2), c = kinv(g3);
      const norm = (v: number[]) => Math.hypot(v[0], v[1], v[2]);
      let lambda = 2 / (norm(a) + norm(b));
      // the floor seen at the bottom of the image lies in front of the camera (positive depth)
      if (lambda * (near[0] * a[2] + near[1] * b[2] + c[2]) < 0) lambda = -lambda;
      const r1 = a.map((x) => x * lambda), r2 = b.map((x) => x * lambda), t = c.map((x) => x * lambda);
      const r3 = [r1[1] * r2[2] - r1[2] * r2[1], r1[2] * r2[0] - r1[0] * r2[2], r1[0] * r2[1] - r1[1] * r2[0]];
      // camera centre C = -Rᵀ t with R = [r1 r2 r3] (columns)
      const C = [
        -(r1[0] * t[0] + r1[1] * t[1] + r1[2] * t[2]),
        -(r2[0] * t[0] + r2[1] * t[1] + r2[2] * t[2]),
        -(r3[0] * t[0] + r3[1] * t[1] + r3[2] * t[2]),
      ];
      const reach = near ? Math.hypot(C[0] - near[0], C[1] - near[1]) : Infinity;
      if (C.every(Number.isFinite) && C[2] > 0.3 && C[2] < 20 && reach < 40) {
        return { position: [C[0], C[1]], height: C[2], target, method: "pinhole" };
      }
    }
  }
  if (!near) return null;
  let position: Vec2 = near;
  if (mid) {
    const dx = mid[0] - near[0], dy = mid[1] - near[1];
    const L = Math.hypot(dx, dy);
    if (L > 1e-6) {
      const back = Math.min(1.2, 0.3 * L);
      position = [near[0] - (dx / L) * back, near[1] - (dy / L) * back];
    }
  }
  return { position, height: null, target, method: "edge" };
}
