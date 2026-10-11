// Pure geometry for the Lab's SVG views (camera path, height histogram, floor plan), drawn at true pixel size.
// Plan coordinates are metres with +y pointing up; SVG y points down. Covered by geometry.test.ts.
import type { HistogramChartData, LabObject, PlanData, PlanOpening, PlanWall, TrajectoryData } from "../api/lab";
import type { Vec2 } from "../api/types";

export interface Bounds { minX: number; minY: number; maxX: number; maxY: number }

const finite2 = (p: readonly number[] | null | undefined): p is Vec2 =>
  !!p && Number.isFinite(p[0]) && Number.isFinite(p[1]);

export function bounds(points: readonly (readonly number[])[]): Bounds | null {
  let b: Bounds | null = null;
  for (const p of points) {
    if (!finite2(p)) continue;
    if (!b) b = { minX: p[0], minY: p[1], maxX: p[0], maxY: p[1] };
    else {
      b.minX = Math.min(b.minX, p[0]);
      b.minY = Math.min(b.minY, p[1]);
      b.maxX = Math.max(b.maxX, p[0]);
      b.maxY = Math.max(b.maxY, p[1]);
    }
  }
  return b;
}

/** Grows a box to at least `min` in both directions (around its centre). */
export function atLeast(b: Bounds, min: number): Bounds {
  const w = b.maxX - b.minX;
  const h = b.maxY - b.minY;
  const gx = Math.max(0, min - w) / 2;
  const gy = Math.max(0, min - h) / 2;
  return { minX: b.minX - gx, maxX: b.maxX + gx, minY: b.minY - gy, maxY: b.maxY + gy };
}

export interface Fit {
  /** Pixels per unit. */
  scale: number;
  x: (wx: number) => number;
  y: (wy: number) => number;
}

/** Equal-aspect fit of a box into width × height (minus padding), centred, with +y up. */
export function fitBox(b: Bounds, width: number, height: number, pad = 16): Fit {
  const w = Math.max(1e-9, b.maxX - b.minX);
  const h = Math.max(1e-9, b.maxY - b.minY);
  const aw = Math.max(1, width - 2 * pad);
  const ah = Math.max(1, height - 2 * pad);
  const scale = Math.min(aw / w, ah / h);
  const ox = pad + (aw - scale * w) / 2;
  const oy = pad + (ah - scale * h) / 2;
  return { scale, x: (wx) => ox + (wx - b.minX) * scale, y: (wy) => oy + (b.maxY - wy) * scale };
}

/** A "nice" step (1, 2 or 5 × 10^k) giving about `target` intervals over `range`. */
export function niceStep(range: number, target = 5): number {
  if (!(range > 0) || !Number.isFinite(range)) return 1;
  const raw = range / Math.max(1, target);
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p;
}

/** Multiples of `step` inside [min, max] (rounded to kill float noise). */
export function ticks(min: number, max: number, step: number): number[] {
  if (!(step > 0) || !Number.isFinite(min) || !Number.isFinite(max) || max < min) return [];
  const out: number[] = [];
  const digits = Math.max(0, -Math.floor(Math.log10(step)) + 1);
  for (let v = Math.ceil(min / step - 1e-9) * step; v <= max + step * 1e-9 && out.length < 200; v += step) {
    out.push(Number(v.toFixed(digits)));
  }
  return out;
}

const r1 = (v: number) => Math.round(v * 10) / 10;

/** "0 m", "1.5 m", "2 m". */
export function meterLabel(v: number): string {
  const s = Math.abs(v) < 1e-9 ? "0" : Number(v.toFixed(2)).toString();
  return `${s} m`;
}

// ------------------------------------------------------------------------------------------- camera path
export interface Seg { x1: number; y1: number; x2: number; y2: number; /** 0 at the start, 1 at the end */ t: number }
export interface Arrow { x: number; y: number; points: string; t: number }

export interface TrajectoryShape {
  width: number;
  height: number;
  count: number;
  segments: Seg[];
  dots: { x: number; y: number; t: number }[];
  arrows: Arrow[];
  start: { x: number; y: number } | null;
  end: { x: number; y: number } | null;
  /** Grid lines (metres) when the path is in metres. */
  grid: { x: number[]; y: number[] };
  scaleBar: { x: number; y: number; length: number; label: string } | null;
  outline: string | null;
  metric: boolean;
  pathLength: number;
}

/**
 * Top-down camera path: segments coloured by time, an arrow for every few cameras showing where it looked,
 * start/end markers, a metre grid and scale bar (metric paths), and the room outline behind it when known.
 */
export function trajectoryShape(traj: TrajectoryData, width: number, height: number, opts: { pad?: number; outline?: Vec2[] | null; maxArrows?: number } = {}): TrajectoryShape {
  const cams = traj.cameras.filter((c) => finite2(c.p)).slice().sort((a, b) => (a.i ?? 0) - (b.i ?? 0));
  const pts: Vec2[] = cams.map((c) => [c.p[0], c.p[1]]);
  const outline = (opts.outline ?? []).filter(finite2);
  const metric = traj.units !== "relative";
  const raw = bounds([...pts, ...outline]) ?? { minX: 0, minY: 0, maxX: 1, maxY: 1 };
  const span = Math.max(raw.maxX - raw.minX, raw.maxY - raw.minY);
  const box = atLeast(raw, metric ? 1 : span * 0.2 || 1);
  const fit = fitBox(box, width, height, opts.pad ?? 26);
  const sp = pts.map(([x, y]) => ({ x: fit.x(x), y: fit.y(y) }));
  const n = sp.length;
  const tAt = (i: number) => (n > 1 ? i / (n - 1) : 0);
  const segments: Seg[] = [];
  let pathLength = 0;
  for (let i = 1; i < n; i++) {
    segments.push({ x1: r1(sp[i - 1].x), y1: r1(sp[i - 1].y), x2: r1(sp[i].x), y2: r1(sp[i].y), t: tAt(i - 0.5) });
    pathLength += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  }
  const arrows: Arrow[] = [];
  const maxArrows = opts.maxArrows ?? 28;
  const every = Math.max(1, Math.ceil(n / maxArrows));
  const len = Math.max(9, Math.min(16, fit.scale * 0.3));
  for (let i = 0; i < n; i += every) {
    const d = cams[i].d;
    if (!d || !Number.isFinite(d[0]) || !Number.isFinite(d[1])) continue;
    const dx = d[0];
    const dy = -d[1];
    const m = Math.hypot(dx, dy);
    if (m < 0.25) continue; // looking (almost) straight up or down: no useful heading
    const ux = dx / m;
    const uy = dy / m;
    const tipX = sp[i].x + ux * len;
    const tipY = sp[i].y + uy * len;
    const bx = sp[i].x + ux * len * 0.45;
    const by = sp[i].y + uy * len * 0.45;
    const w = len * 0.32;
    arrows.push({
      x: r1(sp[i].x), y: r1(sp[i].y), t: tAt(i),
      points: `${r1(tipX)},${r1(tipY)} ${r1(bx - uy * w)},${r1(by + ux * w)} ${r1(bx + uy * w)},${r1(by - ux * w)}`,
    });
  }
  const grid = { x: [] as number[], y: [] as number[] };
  let scaleBar: TrajectoryShape["scaleBar"] = null;
  if (metric && n > 0) {
    const step = niceStep(Math.max(box.maxX - box.minX, box.maxY - box.minY), 8);
    const g = Math.max(step, 0.5);
    // world extent of the whole drawing area (the box is centred inside it)
    const wMin = box.minX - fit.x(box.minX) / fit.scale;
    const wMax = box.minX + (width - fit.x(box.minX)) / fit.scale;
    const hMax = box.maxY + fit.y(box.maxY) / fit.scale;
    const hMin = box.maxY - (height - fit.y(box.maxY)) / fit.scale;
    grid.x = ticks(wMin, wMax, g).map((v) => r1(fit.x(v)));
    grid.y = ticks(hMin, hMax, g).map((v) => r1(fit.y(v)));
    const barM = niceStep((width * 0.18) / fit.scale, 1);
    scaleBar = { x: 14, y: height - 14, length: r1(barM * fit.scale), label: meterLabel(barM) };
  }
  return {
    width, height, count: n, segments, arrows, metric, pathLength,
    dots: sp.map((p, i) => ({ x: r1(p.x), y: r1(p.y), t: tAt(i) })),
    start: n ? { x: r1(sp[0].x), y: r1(sp[0].y) } : null,
    end: n > 1 ? { x: r1(sp[n - 1].x), y: r1(sp[n - 1].y) } : null,
    grid, scaleBar,
    outline: outline.length >= 3 ? `M${outline.map(([x, y]) => `${r1(fit.x(x))},${r1(fit.y(y))}`).join("L")}Z` : null,
  };
}

// ------------------------------------------------------------------------------------------- height histogram
export interface HistogramMark { key: string; label: string; value: number; y: number }

export interface HistogramShape {
  width: number;
  height: number;
  area: string;
  line: string;
  ticks: { y: number; label: string }[];
  marks: HistogramMark[];
  plot: { left: number; right: number; top: number; bottom: number };
  max: number;
  /** Height (m) → pixel row. */
  yOf: (m: number) => number;
}

/**
 * Heights of horizontal surfaces as a sideways histogram: height runs up the y axis (floor at the bottom, ceiling at
 * the top, like a cut through the room) and the count runs right on a square-root scale, so a table top with a few
 * hundred points still shows next to a floor with tens of thousands while stray single points stay invisible.
 */
export function histogramShape(chart: HistogramChartData, width: number, height: number, opts: { cameraHeight?: number | null; pad?: { l: number; r: number; t: number; b: number } } = {}): HistogramShape {
  const pad = opts.pad ?? { l: 46, r: 92, t: 14, b: 26 };
  const values = (chart.values || []).map((v) => (Number.isFinite(v) && v > 0 ? v : 0));
  const bin = chart.bin_m > 0 ? chart.bin_m : 0.02;
  const origin = Number.isFinite(chart.origin_m) ? chart.origin_m : 0;
  const top = origin + values.length * bin;
  const floor = chart.marks?.floor;
  const ceiling = chart.marks?.ceiling;
  const cam = opts.cameraHeight;
  const extra = [floor, ceiling, cam].filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  let lo = Math.min(origin, ...extra);
  let hi = Math.max(top, ...extra.map((v) => v + 0.05));
  if (!(hi > lo)) hi = lo + 1;
  const pl = pad.l;
  const pr = width - pad.r;
  const pt = pad.t;
  const pb = height - pad.b;
  const yOf = (m: number) => pt + ((hi - m) / (hi - lo)) * (pb - pt);
  const max = values.reduce((a, b) => Math.max(a, b), 0);
  const smax = Math.sqrt(max) || 1;
  const xOf = (v: number) => pl + (Math.sqrt(v) / smax) * (pr - pl);
  let area = "";
  let line = "";
  if (values.length) {
    const parts: string[] = [];
    values.forEach((v, i) => {
      const x = r1(xOf(v));
      parts.push(`L${x},${r1(yOf(origin + i * bin))}`, `L${x},${r1(yOf(origin + (i + 1) * bin))}`);
    });
    area = `M${r1(pl)},${r1(yOf(origin))}${parts.join("")}L${r1(pl)},${r1(yOf(top))}Z`;
    line = `M${parts[0].slice(1)}${parts.slice(1).join("")}`;
  }
  const step = niceStep(hi - lo, 6);
  const tickVals = ticks(lo, hi, step < 0.5 ? 0.5 : step);
  const marks: HistogramMark[] = [];
  if (typeof floor === "number" && Number.isFinite(floor)) marks.push({ key: "floor", label: "Floor", value: floor, y: r1(yOf(floor)) });
  if (typeof cam === "number" && Number.isFinite(cam)) marks.push({ key: "camera", label: "Camera", value: cam, y: r1(yOf(cam)) });
  if (typeof ceiling === "number" && Number.isFinite(ceiling)) marks.push({ key: "ceiling", label: "Ceiling", value: ceiling, y: r1(yOf(ceiling)) });
  return {
    width, height, area, line, max, yOf,
    ticks: tickVals.map((v) => ({ y: r1(yOf(v)), label: meterLabel(v) })),
    marks, plot: { left: pl, right: pr, top: pt, bottom: pb },
  };
}

// ------------------------------------------------------------------------------------------- floor plan
export interface PlanLine { x1: number; y1: number; x2: number; y2: number; w: number; kind: string }
export interface PlanObjectShape { key: string; points: string; cx: number; cy: number; label: string; w: number; h: number }

export interface PlanShape {
  width: number;
  height: number;
  scale: number;
  outline: string | null;
  walls: PlanLine[];
  openings: PlanLine[];
  columns: { x: number; y: number; s: number }[];
  cameras: string | null;
  cameraStart: { x: number; y: number } | null;
  objects: PlanObjectShape[];
  dims: { w: { value: number; x: number; y: number } | null; d: { value: number; x: number; y: number } | null };
  grid: { x: number[]; y: number[] };
  counts: { walls: number; doors: number; windows: number; openings: number };
}

/** Plan coordinates of an opening: its stored end points, else computed from the wall (offset along a → b). */
export function openingEnds(op: PlanOpening, wall: PlanWall | undefined): [Vec2, Vec2] | null {
  if (finite2(op.a) && finite2(op.b)) return [op.a, op.b];
  if (!wall || !finite2(wall.a) || !finite2(wall.b) || !Number.isFinite(op.offset) || !(op.width > 0)) return null;
  const L = Math.hypot(wall.b[0] - wall.a[0], wall.b[1] - wall.a[1]);
  if (L < 1e-6) return null;
  const dx = (wall.b[0] - wall.a[0]) / L;
  const dy = (wall.b[1] - wall.a[1]) / L;
  const cx = wall.a[0] + dx * (op.offset as number);
  const cy = wall.a[1] + dy * (op.offset as number);
  const h = op.width / 2;
  return [[cx - dx * h, cy - dy * h], [cx + dx * h, cy + dy * h]];
}

/** Corners of an oriented box (rotation in radians, counter-clockwise). */
export function boxCorners(cx: number, cy: number, w: number, d: number, rot = 0): Vec2[] {
  const c = Math.cos(rot);
  const s = Math.sin(rot);
  return ([[-w / 2, -d / 2], [w / 2, -d / 2], [w / 2, d / 2], [-w / 2, d / 2]] as Vec2[]).map(([x, y]) => [cx + x * c - y * s, cy + x * s + y * c]);
}

export function planShape(plan: PlanData, width: number, height: number, opts: { pad?: number; objects?: LabObject[] | null } = {}): PlanShape {
  const outline = (plan.outline || []).filter(finite2);
  const walls = (plan.walls || []).filter((w) => finite2(w.a) && finite2(w.b));
  const objects = (opts.objects || []).filter((o) => finite2(o.center) && Array.isArray(o.size));
  const cams = (plan.cameras || []).filter(finite2);
  const objCorners = objects.map((o) => boxCorners(o.center[0], o.center[1], o.size[0] || 0.1, o.size[1] || 0.1, o.rotation || 0));
  const all: Vec2[] = [...outline, ...walls.flatMap((w) => [w.a, w.b]), ...objCorners.flat(), ...cams];
  const raw = bounds(all) ?? { minX: 0, minY: 0, maxX: 1, maxY: 1 };
  const fit = fitBox(atLeast(raw, 1), width, height, opts.pad ?? 34);
  const P = ([x, y]: Vec2): [number, number] => [r1(fit.x(x)), r1(fit.y(y))];
  const wallById = new Map(walls.filter((w) => w.id).map((w) => [w.id as string, w]));
  const lineOf = (a: Vec2, b: Vec2, w: number, kind: string): PlanLine => {
    const [x1, y1] = P(a);
    const [x2, y2] = P(b);
    return { x1, y1, x2, y2, w: r1(w), kind };
  };
  const openings: PlanLine[] = [];
  for (const op of plan.openings || []) {
    const wall = op.wall_id ? wallById.get(op.wall_id) : undefined;
    const ends = openingEnds(op, wall);
    if (!ends) continue;
    const th = Math.max(4, (wall?.thickness ?? 0.15) * fit.scale + 3);
    openings.push(lineOf(ends[0], ends[1], th, op.kind === "door" || op.kind === "window" ? op.kind : "opening"));
  }
  const ob = bounds(outline);
  const dims: PlanShape["dims"] = { w: null, d: null };
  if (ob && outline.length >= 3) {
    // labels sit just outside the walls (drawn outside the outline) and their door / window marks
    const edge = Math.max(6, ...walls.map((w) => (w.thickness ?? 0.12) * fit.scale)) + 4;
    dims.w = { value: ob.maxX - ob.minX, x: r1(fit.x((ob.minX + ob.maxX) / 2)), y: r1(fit.y(ob.minY) + edge + 14) };
    dims.d = { value: ob.maxY - ob.minY, x: r1(fit.x(ob.maxX) + edge + 11), y: r1(fit.y((ob.minY + ob.maxY) / 2)) };
  }
  const gStep = Math.max(1, niceStep(Math.max(raw.maxX - raw.minX, raw.maxY - raw.minY), 10));
  const kinds = (plan.openings || []).map((o) => o.kind);
  return {
    width, height, scale: fit.scale,
    outline: outline.length >= 3 ? `M${outline.map((p) => P(p).join(",")).join("L")}Z` : null,
    walls: walls.map((w) => lineOf(w.a, w.b, Math.max(2.5, (w.thickness ?? 0.12) * fit.scale), w.kind || "wall")),
    openings,
    columns: (plan.columns || []).filter((c) => finite2(c.center)).map((c) => {
      const [x, y] = P(c.center);
      return { x, y, s: r1(Math.max(4, 0.3 * fit.scale)) };
    }),
    cameras: cams.length > 1 ? cams.map((p) => P(p).join(",")).join(" ") : null,
    cameraStart: cams.length ? (() => { const [x, y] = P(cams[0]); return { x, y }; })() : null,
    objects: objects.map((o, i) => {
      const pts = objCorners[i].map((p) => P(p));
      const [cx, cy] = P(o.center);
      return {
        key: o.key || String(i), points: pts.map((p) => p.join(",")).join(" "), cx, cy,
        label: o.label || o.category, w: r1((o.size[0] || 0) * fit.scale), h: r1((o.size[1] || 0) * fit.scale),
      };
    }),
    dims,
    grid: {
      x: ticks(raw.minX, raw.maxX, gStep).map((v) => r1(fit.x(v))),
      y: ticks(raw.minY, raw.maxY, gStep).map((v) => r1(fit.y(v))),
    },
    counts: {
      walls: walls.length, doors: kinds.filter((k) => k === "door").length, windows: kinds.filter((k) => k === "window").length,
      openings: kinds.filter((k) => k !== "door" && k !== "window").length,
    },
  };
}
