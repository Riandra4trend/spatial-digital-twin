import type { Layout, Opening, Vec2, Wall } from "../api/types";
import { dist, openingInterval, wallFrame } from "../lib/geometry";

export interface View { s: number; tx: number; ty: number } // screen = (x*s + tx, -y*s + ty)

export const toScreen = (v: View, p: Vec2): Vec2 => [p[0] * v.s + v.tx, -p[1] * v.s + v.ty];
export const toWorld = (v: View, sx: number, sy: number): Vec2 => [(sx - v.tx) / v.s, -(sy - v.ty) / v.s];

export function fitView(bounds: [number, number, number, number], w: number, h: number, margin = 40): View {
  const [x0, y0, x1, y1] = bounds;
  const bw = Math.max(x1 - x0, 1), bh = Math.max(y1 - y0, 1);
  const s = Math.max(5, Math.min((w - 2 * margin) / bw, (h - 2 * margin) / bh));
  return { s, tx: w / 2 - ((x0 + x1) / 2) * s, ty: h / 2 + ((y0 + y1) / 2) * s };
}

export function layoutBounds(l: Layout): [number, number, number, number] {
  const pts: Vec2[] = [...l.walls.flatMap((w) => [w.a, w.b]), ...l.rooms.flatMap((r) => r.polygon), ...l.zones.flatMap((z) => z.polygon),
    ...l.objects.map((o) => o.position)];
  if (!pts.length) return [-5, -5, 5, 5];
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of pts) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
  return [x0, y0, x1, y1];
}

/** Wall outline pieces between door openings (windows are drawn on top of a continuous wall). */
export function wallPieces(w: Wall, openings: Opening[]): Vec2[][] {
  const f = wallFrame(w);
  const t = w.thickness / 2;
  const gaps = openings.filter((o) => o.wall_id === w.id && o.kind !== "window").map((o) => openingInterval(o, w)).sort((a, b) => a[0] - b[0]);
  const out: Vec2[][] = [];
  let s = 0;
  for (const [g0, g1] of gaps) {
    if (g0 > s + 1e-3) out.push([f.at(s, -t), f.at(g0, -t), f.at(g0, t), f.at(s, t)]);
    s = Math.max(s, g1);
  }
  if (f.L > s + 1e-3) out.push([f.at(s, -t), f.at(f.L, -t), f.at(f.L, t), f.at(s, t)]);
  return out;
}

/** Door leaf and swing arc (world coordinates). The arc is sampled so it is unaffected by the y-flip. */
export function doorSymbol(o: Opening, w: Wall): { leaf: [Vec2, Vec2]; arc: Vec2[] } {
  const f = wallFrame(w);
  const [s0, s1] = openingInterval(o, w);
  const t = w.thickness / 2;
  const side = o.swing === "out" ? -1 : 1;
  const r = s1 - s0;
  const hinge = f.at(s0, side * t);
  const arc: Vec2[] = [];
  for (let k = 0; k <= 12; k++) {
    const a = (k / 12) * (Math.PI / 2);
    arc.push(f.at(s0 + r * Math.cos(a), side * (t + r * Math.sin(a))));
  }
  return { leaf: [hinge, f.at(s0, side * (t + r))], arc };
}

/** Offset a simple polygon inwards (counter-clockwise vertices) by d using edge-line intersections. */
export function offsetPolygon(poly: Vec2[], d: number): Vec2[] {
  const n = poly.length;
  let area = 0;
  for (let i = 0; i < n; i++) area += poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1];
  const pts = area < 0 ? [...poly].reverse() : poly;
  const lines = pts.map((p, i) => {
    const q = pts[(i + 1) % n];
    const L = dist(p, q) || 1;
    const nx = -(q[1] - p[1]) / L, ny = (q[0] - p[0]) / L; // left normal = inside for CCW
    return { p: [p[0] + nx * d, p[1] + ny * d] as Vec2, u: [(q[0] - p[0]) / L, (q[1] - p[1]) / L] as Vec2 };
  });
  return lines.map((l, i) => {
    const m = lines[(i + n - 1) % n];
    const det = m.u[0] * -l.u[1] - m.u[1] * -l.u[0];
    if (Math.abs(det) < 1e-9) return l.p;
    const dx = l.p[0] - m.p[0], dy = l.p[1] - m.p[1];
    const t = (dx * -l.u[1] - dy * -l.u[0]) / det;
    return [m.p[0] + m.u[0] * t, m.p[1] + m.u[1] * t] as Vec2;
  });
}

/** A text label on the plan, in screen pixels (`x`, `y` = the SVG text anchor point on the baseline). */
export interface PlanLabel {
  key: string;
  text: string;
  x: number;
  y: number;
  fontSize: number;
  anchor: "start" | "middle";
}

/** Approximate screen box of a label (the UI font averages ~0.56 em per character). */
export function labelBox(l: PlanLabel, pad = 2): [number, number, number, number] {
  const w = l.text.length * l.fontSize * 0.56;
  const x0 = l.anchor === "middle" ? l.x - w / 2 : l.x;
  return [x0 - pad, l.y - l.fontSize * 0.8 - pad, x0 + w + pad, l.y + l.fontSize * 0.25 + pad];
}

/**
 * Greedy label placement: keeps labels in the given (priority) order and drops any that would overlap one already
 * kept, so stacked names ("Entrance" zone, door and key point) never print on top of each other.
 */
export function placeLabels<T extends PlanLabel>(labels: T[], pad = 2): T[] {
  const kept: T[] = [];
  const boxes: [number, number, number, number][] = [];
  for (const l of labels) {
    if (!l.text) continue;
    const b = labelBox(l, pad);
    if (boxes.some((o) => b[0] < o[2] && o[0] < b[2] && b[1] < o[3] && o[1] < b[3])) continue;
    kept.push(l);
    boxes.push(b);
  }
  return kept;
}
