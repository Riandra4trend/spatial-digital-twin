// Client-side plan geometry for instant feedback while editing (the server stays the authority for checks).
import type { Layout, LayoutObject, Opening, Vec2, Wall } from "../api/types";

export const uid = (prefix: string) => `${prefix}_${Math.random().toString(16).slice(2, 12)}`;

export const rot = (p: Vec2, a: number): Vec2 => [p[0] * Math.cos(a) - p[1] * Math.sin(a), p[0] * Math.sin(a) + p[1] * Math.cos(a)];
export const add = (a: Vec2, b: Vec2): Vec2 => [a[0] + b[0], a[1] + b[1]];
export const sub = (a: Vec2, b: Vec2): Vec2 => [a[0] - b[0], a[1] - b[1]];
export const dist = (a: Vec2, b: Vec2) => Math.hypot(a[0] - b[0], a[1] - b[1]);
export const normAngle = (a: number) => ((((a + Math.PI) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI)) - Math.PI;

/** Footprint polygon (counter-clockwise). Round items are approximated by a 24-gon. */
export function footprint(o: Pick<LayoutObject, "position" | "rotation" | "size" | "shape">, pad = 0): Vec2[] {
  const hw = o.size[0] / 2 + pad, hd = o.size[1] / 2 + pad;
  const local: Vec2[] = o.shape === "round"
    ? Array.from({ length: 24 }, (_, i) => [hw * Math.cos((2 * Math.PI * i) / 24), hd * Math.sin((2 * Math.PI * i) / 24)] as Vec2)
    : [[-hw, -hd], [hw, -hd], [hw, hd], [-hw, hd]];
  return local.map((p) => add(rot(p, o.rotation), o.position));
}

export function polygonArea(poly: Vec2[]): number {
  let s = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x1, y1] = poly[i];
    const [x2, y2] = poly[(i + 1) % poly.length];
    s += x1 * y2 - x2 * y1;
  }
  return Math.abs(s) / 2;
}

export function pointInPolygon(p: Vec2, poly: Vec2[]): boolean {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if (yi > p[1] !== yj > p[1] && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function axes(poly: Vec2[]): Vec2[] {
  return poly.map((p, i) => {
    const q = poly[(i + 1) % poly.length];
    const e = sub(q, p);
    const l = Math.hypot(e[0], e[1]) || 1;
    return [-e[1] / l, e[0] / l] as Vec2;
  });
}

function project(poly: Vec2[], ax: Vec2): [number, number] {
  let lo = Infinity, hi = -Infinity;
  for (const p of poly) {
    const d = p[0] * ax[0] + p[1] * ax[1];
    lo = Math.min(lo, d);
    hi = Math.max(hi, d);
  }
  return [lo, hi];
}

/** Separating-axis overlap depth of two convex polygons (0 when they do not overlap). */
export function overlapDepth(a: Vec2[], b: Vec2[]): number {
  let depth = Infinity;
  for (const ax of [...axes(a), ...axes(b)]) {
    const [a0, a1] = project(a, ax), [b0, b1] = project(b, ax);
    const o = Math.min(a1, b1) - Math.max(a0, b0);
    if (o <= 0) return 0;
    depth = Math.min(depth, o);
  }
  return depth;
}

export function segPointDist(p: Vec2, a: Vec2, b: Vec2): number {
  const ab = sub(b, a), ap = sub(p, a);
  const l2 = ab[0] ** 2 + ab[1] ** 2;
  const t = l2 ? Math.max(0, Math.min(1, (ap[0] * ab[0] + ap[1] * ab[1]) / l2)) : 0;
  return dist(p, [a[0] + t * ab[0], a[1] + t * ab[1]]);
}

/** Minimum distance between two convex polygons (0 if they overlap). */
export function polygonDistance(a: Vec2[], b: Vec2[]): number {
  if (overlapDepth(a, b) > 0) return 0;
  let d = Infinity;
  for (let i = 0; i < a.length; i++) for (const p of b) d = Math.min(d, segPointDist(p, a[i], a[(i + 1) % a.length]));
  for (let i = 0; i < b.length; i++) for (const p of a) d = Math.min(d, segPointDist(p, b[i], b[(i + 1) % b.length]));
  return d;
}

export const snap = (v: number, step: number) => (step > 0 ? Math.round(v / step) * step : v);
export const snapAngle = (a: number, stepDeg: number) => (stepDeg > 0 ? snap(a, (stepDeg * Math.PI) / 180) : a);

export function wallFrame(w: Wall) {
  const L = dist(w.a, w.b) || 1e-9;
  const u: Vec2 = [(w.b[0] - w.a[0]) / L, (w.b[1] - w.a[1]) / L];
  const n: Vec2 = [-u[1], u[0]];
  const at = (s: number, off = 0): Vec2 => [w.a[0] + u[0] * s + n[0] * off, w.a[1] + u[1] * s + n[1] * off];
  return { L, u, n, at };
}

export function wallPolygon(w: Wall): Vec2[] {
  const f = wallFrame(w);
  const t = w.thickness / 2;
  return [f.at(0, -t), f.at(f.L, -t), f.at(f.L, t), f.at(0, t)];
}

export function openingInterval(op: Opening, w: Wall): [number, number] {
  const L = dist(w.a, w.b);
  const half = Math.min(op.width, L) / 2;
  const c = Math.min(Math.max(op.offset, half), L - half);
  return [c - half, c + half];
}

/** Project a point onto a wall: along-wall offset and perpendicular distance. */
export function projectOnWall(p: Vec2, w: Wall): { s: number; d: number } {
  const f = wallFrame(w);
  const ap = sub(p, w.a);
  return { s: ap[0] * f.u[0] + ap[1] * f.u[1], d: Math.abs(ap[0] * f.n[0] + ap[1] * f.n[1]) };
}

export function nearestWall(p: Vec2, walls: Wall[], maxDist = 0.6): { wall: Wall; s: number } | null {
  let best: { wall: Wall; s: number } | null = null, bd = maxDist;
  for (const w of walls) {
    const { s, d } = projectOnWall(p, w);
    const L = dist(w.a, w.b);
    if (s >= 0 && s <= L && d < bd) {
      bd = d;
      best = { wall: w, s };
    }
  }
  return best;
}

export interface Guide { a: Vec2; b: Vec2 }

/** Snap a moving object's edges/centre to other objects' edges/centres (alignment guides). */
export function alignmentSnap(moving: LayoutObject, others: LayoutObject[], threshold: number): { pos: Vec2; guides: Guide[] } {
  const mb = bbox(footprint(moving));
  const xsM = [mb[0], (mb[0] + mb[2]) / 2, mb[2]], ysM = [mb[1], (mb[1] + mb[3]) / 2, mb[3]];
  let dx = 0, dy = 0, bestX = threshold, bestY = threshold;
  let gx: Guide | null = null, gy: Guide | null = null;
  for (const o of others) {
    if (o.id === moving.id) continue;
    const ob = bbox(footprint(o));
    const xsO = [ob[0], (ob[0] + ob[2]) / 2, ob[2]], ysO = [ob[1], (ob[1] + ob[3]) / 2, ob[3]];
    for (const xm of xsM) for (const xo of xsO) if (Math.abs(xo - xm) < bestX) {
      bestX = Math.abs(xo - xm); dx = xo - xm;
      gx = { a: [xo, Math.min(mb[1], ob[1]) - 0.3], b: [xo, Math.max(mb[3], ob[3]) + 0.3] };
    }
    for (const ym of ysM) for (const yo of ysO) if (Math.abs(yo - ym) < bestY) {
      bestY = Math.abs(yo - ym); dy = yo - ym;
      gy = { a: [Math.min(mb[0], ob[0]) - 0.3, yo], b: [Math.max(mb[2], ob[2]) + 0.3, yo] };
    }
  }
  return { pos: [moving.position[0] + dx, moving.position[1] + dy], guides: [gx, gy].filter(Boolean) as Guide[] };
}

export function bbox(poly: Vec2[]): [number, number, number, number] {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of poly) {
    x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
  }
  return [x0, y0, x1, y1];
}

const OVERLAY = new Set(["floor_finish"]);
const TUCK_GUESTS = new Set(["chair", "stool"]);
const TUCK_HOSTS = new Set(["table", "desk", "counter", "booth", "checkout"]);

/** Ids of objects that overlap another object or a wall (instant red highlight while dragging). */
export function liveCollisions(layout: Layout, ids?: Set<string>): Set<string> {
  const out = new Set<string>();
  const objs = layout.objects.filter((o) => !OVERLAY.has(o.category));
  const fps = new Map(objs.map((o) => [o.id, footprint(o)]));
  const boxes = new Map(objs.map((o) => [o.id, bbox(fps.get(o.id)!)]));
  const walls = layout.walls.map((w) => ({ w, poly: wallPolygon(w), box: bbox(wallPolygon(w)) }));
  const doorGaps = new Map<string, [number, number][]>();
  for (const op of layout.openings) {
    const w = layout.walls.find((x) => x.id === op.wall_id);
    if (w && op.kind !== "window") doorGaps.set(w.id, [...(doorGaps.get(w.id) || []), openingInterval(op, w)]);
  }
  const hit = (a: number[], b: number[]) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
  for (const a of objs) {
    if (ids && !ids.has(a.id)) continue;
    const fa = fps.get(a.id)!, ba = boxes.get(a.id)!;
    for (const b of objs) {
      if (a.id === b.id || !hit(ba, boxes.get(b.id)!)) continue;
      if (a.elevation >= b.elevation + b.size[2] || b.elevation >= a.elevation + a.size[2]) continue;
      const d = overlapDepth(fa, fps.get(b.id)!);
      if (d > 0.01) {
        const tuck = (TUCK_GUESTS.has(a.category) && TUCK_HOSTS.has(b.category)) || (TUCK_GUESTS.has(b.category) && TUCK_HOSTS.has(a.category));
        if (tuck && d < 0.35) continue;
        out.add(a.id);
        out.add(b.id);
      }
    }
    if (a.elevation < 2) {
      for (const { w, poly, box } of walls) {
        if (!hit(ba, box) || overlapDepth(fa, poly) <= 0.015) continue;
        const { s } = projectOnWall(a.position, w);
        const inGap = (doorGaps.get(w.id) || []).some(([s0, s1]) => s >= s0 && s <= s1);
        if (!inGap) out.add(a.id);
      }
    }
  }
  return out;
}

export function capacity(layout: Layout): number {
  return layout.objects.reduce((s, o) => s + (o.seats || 0), 0);
}

export function fmtM(v: number | null | undefined, digits = 2): string {
  return v === null || v === undefined || !Number.isFinite(v) ? "–" : `${v.toFixed(digits)} m`;
}

/** Clone a layout deeply (plain JSON data). */
export const cloneLayout = (l: Layout): Layout => structuredClone(l);
