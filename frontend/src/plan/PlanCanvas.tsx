import { Cctv, Maximize2 } from "lucide-react";
import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import type {
  Avatar, Comment, HeatGrid, Layout, LayoutObject, LibraryItem, LiveSnapshot, Opening, RouteMetric, Vec2, Violation, Wall, Zone,
} from "../api/types";
import {
  alignmentSnap, bbox, dist, footprint, liveCollisions, nearestWall, normAngle, openingInterval, pointInPolygon, rot, snap,
  snapAngle, sub, uid, type Guide,
} from "../lib/geometry";
import { useEditor, type MeasureItem } from "../store/editor";
import { heatRgba } from "../theme/vizPalette";
import { OBJECT_FALLBACK, ZONE_COLORS } from "../viewer/colors";
import { AvatarMotion, type MotionFrame } from "./avatarMotion";
import { doorSymbol, fitView, layoutBounds, offsetPolygon, placeLabels, toScreen, toWorld, wallPieces, type PlanLabel, type View } from "./planMath";
import "./plan.css";

/** A camera drawn on the plan: its field of view on the floor and an icon where it hangs. */
export interface PlanCamera {
  id: string;
  name?: string;
  /** Field of view on the floor (plan metres), e.g. `camera.coverage`. */
  coverage?: Vec2[] | null;
  /** Where the camera hangs (plan metres); no icon without it. */
  position?: Vec2 | null;
  /** Streaming right now: solid outline and a pulsing icon. */
  live?: boolean;
  /** Emphasised (being calibrated, hovered). */
  active?: boolean;
}

/** Themed plan colours (CSS custom properties, so SVG follows light/dark without re-rendering). */
const C = {
  sel: "var(--viz-sel)",
  danger: "var(--viz-danger)",
  warning: "var(--viz-warning)",
  info: "var(--viz-info)",
  exit: "var(--viz-exit)",
  measure: "var(--viz-measure)",
  guide: "var(--viz-guide)",
  glass: "var(--viz-glass)",
  window: "var(--viz-window)",
  queue: "var(--viz-queue)",
  flow: "var(--viz-flow)",
  camera: "var(--viz-camera)",
  cameraFill: "var(--viz-camera-fill)",
  objStroke: "var(--viz-obj-stroke)",
  handle: "var(--viz-handle-fill)",
  tableTop: "var(--viz-table-top)",
  ghost: "var(--diff-ghost)",
} as const;

/** Walking-route colours, in order (same as useVizPalette().routes in 3D). */
const ROUTE_COLORS = ["var(--viz-flow)", "var(--viz-exit)", "var(--viz-guide)", "var(--viz-avatar-customer)"];

/** Avatar colour per role. */
export const AVATAR_COLORS: Record<string, string> = {
  customer: "var(--viz-avatar-customer)",
  employee: "var(--viz-avatar-staff)",
  unknown: "var(--viz-avatar-unknown)",
};

/** Zone label colour: the zone colour pulled towards the text colour, so it reads on light and dark plans. */
const labelColor = (c: string) => `color-mix(in srgb, ${c} 62%, var(--text))`;

export interface PlanCanvasProps {
  layout: Layout;
  library: Map<string, LibraryItem> | null;
  editable?: boolean;
  violations?: Violation[];
  routes?: RouteMetric[];
  heat?: HeatGrid | null;
  measures?: MeasureItem[];
  avatars?: Avatar[];
  queues?: LiveSnapshot["queues"];
  occupied?: Set<string>;
  alerts?: LiveSnapshot["alerts"];
  ghost?: { layout: Layout; colors: Map<string, string> } | null;
  diffColors?: Map<string, string>;
  underlayUrl?: string | null;
  highlight?: string[];
  comments?: Comment[];
  showLabels?: boolean;
  onMeasure?: (kind: "distance" | "area", pts: Vec2[]) => void;
  onPickPoint?: (p: Vec2) => void;
  onCommentAt?: (p: Vec2) => void;
  overlay?: (view: View) => ReactNode;
  /** Cameras: field-of-view polygons and icons (Live page, Cameras page, calibration preview). */
  cameras?: PlanCamera[];
  onCameraClick?: (id: string) => void;
  /** Glide avatars between snapshots over this many ms (0 = jump; live views use 250). */
  avatarSmoothing?: number;
  /** Seconds of fading trail behind each moving avatar (0 = none). */
  avatarTrail?: number;
}

type Drag =
  | { kind: "pan"; sx: number; sy: number; tx: number; ty: number }
  | { kind: "move"; start: Vec2; orig: Map<string, Vec2>; zoneOrig: Map<string, Vec2[]>; kpOrig: Map<string, Vec2> }
  | { kind: "rotate"; id: string; center: Vec2; a0: number; r0: number }
  | { kind: "resize"; id: string; anchor: Vec2; rotation: number }
  | { kind: "band"; a: Vec2; b: Vec2 }
  | { kind: "wallEnd"; id: string; end: "a" | "b" }
  | { kind: "opening"; id: string };

const HANDLE = 7; // px

function polyPath(view: View, poly: Vec2[], close = true): string {
  return poly.map((p, i) => `${i ? "L" : "M"}${toScreen(view, p).map((v) => v.toFixed(1)).join(" ")}`).join("") + (close ? "Z" : "");
}

export function PlanCanvas(props: PlanCanvasProps) {
  const { layout, library, editable = false } = props;
  const svg = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const [view, setView] = useState<View | null>(null);
  const [cursor, setCursor] = useState<Vec2 | null>(null);
  const [draft, setDraft] = useState<Vec2[]>([]);
  const [guides, setGuides] = useState<Guide[]>([]);
  const [colliding, setColliding] = useState<Set<string>>(new Set());
  const [ghostRot, setGhostRot] = useState(0);
  const drag = useRef<Drag | null>(null);
  const pointers = useRef(new Map<number, Vec2>());
  const pinch = useRef<{ d: number; s: number } | null>(null);
  const ed = useEditor();
  const tool = editable ? ed.tool : "select";
  const selection = editable ? ed.selection : [];
  const selSet = useMemo(() => new Set(selection), [selection]);

  // size + initial fit
  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const r = el.getBoundingClientRect();
      setSize({ w: r.width, h: r.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // What "fit" shows: the layout, plus cameras hanging just outside its walls (up to 8 m away).
  const fitBounds = useMemo((): [number, number, number, number] => {
    const b = layoutBounds(layout);
    const pts = (props.cameras || []).map((c) => c.position)
      .filter((p): p is Vec2 => !!p && p[0] > b[0] - 8 && p[0] < b[2] + 8 && p[1] > b[1] - 8 && p[1] < b[3] + 8);
    if (!pts.length) return b;
    return [Math.min(b[0], ...pts.map((p) => p[0] - 0.7)), Math.min(b[1], ...pts.map((p) => p[1] - 0.7)),
      Math.max(b[2], ...pts.map((p) => p[0] + 0.7)), Math.max(b[3], ...pts.map((p) => p[1] + 0.7))];
  }, [layout, props.cameras]);
  useEffect(() => {
    if (!view && size && size.w > 50 && size.h > 50) setView(fitView(fitBounds, size.w, size.h)); // fit once measured
  }, [size, view, fitBounds]);
  useEffect(() => {
    if (ed.focus && view && size && editable) {
      const [x, y] = ed.focus;
      setView({ ...view, tx: size.w / 2 - x * view.s, ty: size.h / 2 + y * view.s });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ed.focus]);
  useEffect(() => { setDraft([]); }, [tool]);

  const violating = useMemo(() => {
    const out = new Set<string>();
    (props.violations || []).forEach((v) => v.severity === "error" && v.element_ids.forEach((i) => out.add(i)));
    colliding.forEach((i) => out.add(i));
    return out;
  }, [props.violations, colliding]);

  const heatUrl = useMemo(() => {
    const h = props.heat;
    if (!h || !h.cols || !h.rows) return null;
    const c = document.createElement("canvas");
    c.width = h.cols;
    c.height = h.rows;
    const ctx = c.getContext("2d")!;
    const img = ctx.createImageData(h.cols, h.rows);
    const max = h.max ?? Math.max(1e-6, ...h.values);
    for (let r = 0; r < h.rows; r++) for (let col = 0; col < h.cols; col++) {
      const t = Math.min(1, h.values[r * h.cols + col] / max);
      const o = ((h.rows - 1 - r) * h.cols + col) * 4; // image rows go down, plan y goes up
      const [R, G, B, A] = heatRgba(t);
      img.data.set([R, G, B, Math.round(A * 255)], o);
    }
    ctx.putImageData(img, 0, 0);
    return c.toDataURL();
  }, [props.heat]);

  useEffect(() => {
    if (!editable || !view) return; // the handlers below exist only once the canvas has a view
    const h = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === "INPUT" || (e.target as HTMLElement)?.tagName === "TEXTAREA") return;
      if (e.key === "Escape") { setDraft([]); }
      if (e.key === "Enter") { if (tool === "wall") finishWalls(false); else if (tool === "zone" || tool === "area") finishPoly(); }
      if (tool === "place" && (e.key === "r" || e.key === "R")) setGhostRot((r) => normAngle(r + (e.shiftKey ? Math.PI / 12 : Math.PI / 2)));
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  });

  if (!view || !size) return <svg ref={svg} className="plan-svg" />;

  const world = (e: { clientX: number; clientY: number }): Vec2 => {
    const r = svg.current!.getBoundingClientRect();
    return toWorld(view, e.clientX - r.left, e.clientY - r.top);
  };
  const snapPt = (p: Vec2, endpoints = true): Vec2 => {
    if (endpoints) {
      for (const w of layout.walls) for (const q of [w.a, w.b]) if (dist(p, q) < 12 / view.s) return [q[0], q[1]];
    }
    return ed.snapOn ? [snap(p[0], ed.snapGrid), snap(p[1], ed.snapGrid)] : p;
  };
  const objAt = (p: Vec2): LayoutObject | undefined =>
    [...layout.objects].reverse().find((o) => pointInPolygon(p, footprint(o, 0.02)));
  const openingAt = (p: Vec2): Opening | undefined => layout.openings.find((op) => {
    const w = layout.walls.find((x) => x.id === op.wall_id);
    if (!w) return false;
    const [s0, s1] = openingInterval(op, w);
    const f = { a: w.a, u: [(w.b[0] - w.a[0]) / dist(w.a, w.b), (w.b[1] - w.a[1]) / dist(w.a, w.b)] };
    const ap = sub(p, f.a);
    const s = ap[0] * f.u[0] + ap[1] * f.u[1];
    const d = Math.abs(ap[0] * -f.u[1] + ap[1] * f.u[0]);
    return s >= s0 && s <= s1 && d < w.thickness / 2 + 0.1;
  });
  const wallAt = (p: Vec2): Wall | undefined => nearestWall(p, layout.walls, 0.25)?.wall;
  const zoneAt = (p: Vec2): Zone | undefined => [...layout.zones].reverse().find((z) => pointInPolygon(p, z.polygon));
  const kpAt = (p: Vec2) => layout.key_points.find((k) => dist(k.position, p) < 10 / view.s);

  const single = selection.length === 1 ? layout.objects.find((o) => o.id === selection[0]) : undefined;

  // ------------------------------------------------------------------------------------------- pointer handling
  const onWheel = (e: React.WheelEvent) => {
    const r = svg.current!.getBoundingClientRect();
    const sx = e.clientX - r.left, sy = e.clientY - r.top;
    const k = Math.exp(-e.deltaY * 0.0015);
    const s = Math.min(600, Math.max(3, view.s * k));
    const p = toWorld(view, sx, sy);
    setView({ s, tx: sx - p[0] * s, ty: sy + p[1] * s });
  };

  const onDown = (e: React.PointerEvent) => {
    (e.target as Element).setPointerCapture?.(e.pointerId);
    const p = world(e);
    pointers.current.set(e.pointerId, [e.clientX, e.clientY]);
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      pinch.current = { d: dist(a, b), s: view.s };
      drag.current = null;
      return;
    }
    if (e.button === 1 || e.button === 2 || e.altKey || !editable) {
      // read-only views pan on drag; a click without movement picks a point (see onUp)
      drag.current = { kind: "pan", sx: e.clientX, sy: e.clientY, tx: view.tx, ty: view.ty };
      return;
    }
    switch (tool) {
      case "place": {
        const it = ed.placing;
        if (!it) return;
        const pos = snapPt(p, false);
        const obj: LayoutObject = {
          id: uid("obj"), level: layout.levels[0]?.id || "L0", library_id: it.id, category: it.category, label: null, position: pos,
          elevation: 0, rotation: ghostRot, size: [...it.size] as [number, number, number], shape: it.shape, seats: it.seats, source: "drawn",
          locked: false, material: { color: it.color }, attributes: {},
        };
        ed.apply((d) => { d.objects.push(obj); });
        ed.select([obj.id]);
        return;
      }
      case "wall": {
        const q = draft.length ? angleSnap(draft[draft.length - 1], snapPt(p), e.shiftKey) : snapPt(p);
        if (draft.length >= 3 && dist(q, draft[0]) < 12 / view.s) return finishWalls(true);
        if (draft.length && dist(q, draft[draft.length - 1]) < 0.02) return finishWalls(false);
        setDraft([...draft, q]);
        return;
      }
      case "door": case "window": {
        const hit = nearestWall(p, layout.walls, 0.5);
        if (!hit) return;
        const L = dist(hit.wall.a, hit.wall.b);
        const width = Math.min(tool === "door" ? 0.9 : 1.2, L);
        const op: Opening = {
          id: uid("open"), wall_id: hit.wall.id, kind: tool, offset: Math.min(Math.max(hit.s, width / 2), L - width / 2), width,
          height: tool === "door" ? 2.1 : 1.4, sill: tool === "door" ? 0 : 0.9, is_exit: false, is_entrance: false,
          swing: tool === "door" ? "in" : "none", source: "drawn",
        };
        ed.apply((d) => { d.openings.push(op); });
        ed.select([op.id]);
        return;
      }
      case "zone": case "measure": case "area": {
        const q = snapPt(p, tool !== "zone");
        if (tool === "measure" && draft.length === 1) {
          props.onMeasure?.("distance", [draft[0], q]);
          setDraft([]);
          return;
        }
        if (draft.length >= 3 && dist(q, draft[0]) < 12 / view.s) return finishPoly();
        setDraft([...draft, q]);
        return;
      }
      case "keypoint": {
        const kp = { id: uid("kp"), level: layout.levels[0]?.id || "L0", name: layout.key_points.some((k) => k.kind === "entrance") ? "Point" : "Entrance",
          kind: (layout.key_points.some((k) => k.kind === "entrance") ? "other" : "entrance") as any, position: snapPt(p, false) };
        ed.apply((d) => { d.key_points.push(kp); });
        ed.select([kp.id]);
        return;
      }
    }
    // select tool: handles first
    const target = e.target as Element;
    const handle = target.getAttribute?.("data-handle");
    if (handle && single) {
      ed.beginGesture();
      if (handle === "rot") {
        drag.current = { kind: "rotate", id: single.id, center: single.position, a0: Math.atan2(p[1] - single.position[1], p[0] - single.position[0]), r0: single.rotation };
      } else {
        const [sx, sy] = handle.split(",").map(Number);
        const anchorLocal: Vec2 = [-sx * single.size[0] / 2, -sy * single.size[1] / 2];
        const anchor = rot(anchorLocal, single.rotation);
        drag.current = { kind: "resize", id: single.id, anchor: [single.position[0] + anchor[0], single.position[1] + anchor[1]], rotation: single.rotation };
      }
      return;
    }
    const endHandle = target.getAttribute?.("data-wallend");
    if (endHandle) {
      const [id, end] = endHandle.split(":");
      ed.beginGesture();
      drag.current = { kind: "wallEnd", id, end: end as "a" | "b" };
      return;
    }
    if (e.button === 0 && props.onCommentAt && e.ctrlKey && e.shiftKey) {
      props.onCommentAt(p);
      return;
    }
    const o = objAt(p);
    const op = !o ? openingAt(p) : undefined;
    const kp = !o && !op ? kpAt(p) : undefined;
    const w = !o && !op && !kp ? wallAt(p) : undefined;
    const z = !o && !op && !kp && !w ? zoneAt(p) : undefined;
    const hitId = o?.id || op?.id || kp?.id || w?.id || z?.id;
    if (!hitId) {
      if (!e.shiftKey) ed.select([]);
      drag.current = { kind: "band", a: p, b: p };
      return;
    }
    const additive = e.shiftKey || e.ctrlKey || e.metaKey;
    let sel = selection;
    if (!selSet.has(hitId) || additive) {
      ed.select([hitId], additive);
      sel = additive ? (selSet.has(hitId) ? selection.filter((i) => i !== hitId) : [...selection, hitId]) : [hitId];
    }
    if (op) {
      ed.beginGesture();
      drag.current = { kind: "opening", id: op.id };
      return;
    }
    const movable = new Set(sel);
    const orig = new Map(layout.objects.filter((x) => movable.has(x.id) && !x.locked).map((x) => [x.id, x.position] as [string, Vec2]));
    const zoneOrig = new Map(layout.zones.filter((x) => movable.has(x.id)).map((x) => [x.id, x.polygon] as [string, Vec2[]]));
    const kpOrig = new Map(layout.key_points.filter((x) => movable.has(x.id)).map((x) => [x.id, x.position] as [string, Vec2]));
    if (orig.size || zoneOrig.size || kpOrig.size) {
      ed.beginGesture();
      drag.current = { kind: "move", start: p, orig, zoneOrig, kpOrig };
    }
  };

  const angleSnap = (from: Vec2, to: Vec2, free: boolean): Vec2 => {
    if (free) return to;
    const a = snapAngle(Math.atan2(to[1] - from[1], to[0] - from[0]), 15);
    const L = ed.snapOn ? snap(dist(from, to), ed.snapGrid) : dist(from, to);
    return [from[0] + L * Math.cos(a), from[1] + L * Math.sin(a)];
  };

  const finishWalls = (closed: boolean) => {
    const pts = draft;
    if (pts.length < 2) { setDraft([]); return; }
    const level = layout.levels[0]?.id || "L0";
    const height = layout.levels[0]?.height || 3;
    const segs: Wall[] = [];
    const n = closed ? pts.length : pts.length - 1;
    for (let i = 0; i < n; i++) {
      const a = pts[i], b = pts[(i + 1) % pts.length];
      if (dist(a, b) > 0.05) segs.push({ id: uid("wall"), level, a, b, thickness: 0.15, height, kind: "wall", source: "drawn" });
    }
    ed.apply((d) => {
      d.walls.push(...segs);
      if (closed && pts.length >= 3) {
        d.rooms.push({ id: uid("room"), level, name: `Room ${d.rooms.length + 1}`, polygon: offsetPolygon(pts, 0.075), source: "drawn" });
      }
    });
    setDraft([]);
  };

  const finishPoly = () => {
    if (draft.length < 3) { setDraft([]); return; }
    if (tool === "zone") {
      const z: Zone = { id: uid("zone"), level: layout.levels[0]?.id || "L0", name: `Zone ${layout.zones.length + 1}`, kind: "seating", polygon: draft };
      ed.apply((d) => { d.zones.push(z); });
      ed.select([z.id]);
    } else if (tool === "area") {
      props.onMeasure?.("area", draft);
    }
    setDraft([]);
  };

  const onMove = (e: React.PointerEvent) => {
    const p = world(e);
    if (pointers.current.has(e.pointerId)) pointers.current.set(e.pointerId, [e.clientX, e.clientY]);
    if (pinch.current && pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      const s = Math.min(600, Math.max(3, pinch.current.s * (dist(a, b) / pinch.current.d)));
      const r = svg.current!.getBoundingClientRect();
      const mx = (a[0] + b[0]) / 2 - r.left, my = (a[1] + b[1]) / 2 - r.top;
      const wp = toWorld(view, mx, my);
      setView({ s, tx: mx - wp[0] * s, ty: my + wp[1] * s });
      return;
    }
    setCursor(tool === "place" ? snapPt(p, false) : p);
    const d = drag.current;
    if (!d) return;
    if (d.kind === "pan") {
      setView({ ...view, tx: d.tx + e.clientX - d.sx, ty: d.ty + e.clientY - d.sy });
    } else if (d.kind === "band") {
      drag.current = { ...d, b: p };
      setGuides([]);
      setCursor(p);
    } else if (d.kind === "move") {
      let dx = p[0] - d.start[0], dy = p[1] - d.start[1];
      if (ed.snapOn) { dx = snap(dx, ed.snapGrid); dy = snap(dy, ed.snapGrid); }
      let g: Guide[] = [];
      if (d.orig.size === 1 && !e.altKey) {
        const [id, o0] = [...d.orig.entries()][0];
        const obj = layout.objects.find((x) => x.id === id);
        if (obj) {
          const moved = { ...obj, position: [o0[0] + dx, o0[1] + dy] as Vec2 };
          const al = alignmentSnap(moved, layout.objects, 8 / view.s);
          dx = al.pos[0] - o0[0];
          dy = al.pos[1] - o0[1];
          g = al.guides;
        }
      }
      setGuides(g);
      ed.apply((draftL) => {
        for (const o of draftL.objects) {
          const o0 = d.orig.get(o.id);
          if (o0) o.position = [o0[0] + dx, o0[1] + dy];
        }
        for (const z of draftL.zones) {
          const z0 = d.zoneOrig.get(z.id);
          if (z0) z.polygon = z0.map(([x, y]) => [x + dx, y + dy]);
        }
        for (const k of draftL.key_points) {
          const k0 = d.kpOrig.get(k.id);
          if (k0) k.position = [k0[0] + dx, k0[1] + dy];
        }
      }, { transient: true });
      setColliding(liveCollisions(useEditor.getState().layout!, new Set(d.orig.keys())));
    } else if (d.kind === "rotate") {
      const a = Math.atan2(p[1] - d.center[1], p[0] - d.center[0]);
      let r = d.r0 + (a - d.a0);
      if (!e.shiftKey) r = snapAngle(r, ed.snapAngleDeg);
      ed.apply((l) => { const o = l.objects.find((x) => x.id === d.id); if (o) o.rotation = normAngle(r); }, { transient: true });
      setColliding(liveCollisions(useEditor.getState().layout!, new Set([d.id])));
    } else if (d.kind === "resize") {
      const local = rot(sub(p, d.anchor), -d.rotation);
      let w = Math.max(0.1, Math.abs(local[0])), dd = Math.max(0.1, Math.abs(local[1]));
      if (ed.snapOn) { w = Math.max(0.1, snap(w, ed.snapGrid)); dd = Math.max(0.1, snap(dd, ed.snapGrid)); }
      const centreLocal: Vec2 = [Math.sign(local[0] || 1) * w / 2, Math.sign(local[1] || 1) * dd / 2];
      const c = rot(centreLocal, d.rotation);
      ed.apply((l) => {
        const o = l.objects.find((x) => x.id === d.id);
        if (o) {
          if (o.shape === "round" && Math.abs(o.size[0] - o.size[1]) < 1e-6) w = dd = Math.max(w, dd);
          o.size = [w, dd, o.size[2]];
          o.position = [d.anchor[0] + c[0], d.anchor[1] + c[1]];
        }
      }, { transient: true });
    } else if (d.kind === "wallEnd") {
      const q = snapPt(p);
      ed.apply((l) => { const w = l.walls.find((x) => x.id === d.id); if (w) w[d.end] = q; }, { transient: true });
    } else if (d.kind === "opening") {
      ed.apply((l) => {
        const op = l.openings.find((x) => x.id === d.id);
        const w = op && l.walls.find((x) => x.id === op.wall_id);
        if (!op || !w) return;
        const L = dist(w.a, w.b);
        const u: Vec2 = [(w.b[0] - w.a[0]) / L, (w.b[1] - w.a[1]) / L];
        const s = (p[0] - w.a[0]) * u[0] + (p[1] - w.a[1]) * u[1];
        op.offset = Math.min(Math.max(ed.snapOn ? snap(s, ed.snapGrid) : s, op.width / 2), L - op.width / 2);
      }, { transient: true });
    }
  };

  const onUp = (e: React.PointerEvent) => {
    pointers.current.delete(e.pointerId);
    if (pointers.current.size < 2) pinch.current = null;
    const d = drag.current;
    drag.current = null;
    if (!d) return;
    if (d.kind === "pan" && props.onPickPoint && e.button === 0 && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < 4) {
      props.onPickPoint(world(e));
    }
    if (d.kind === "band") {
      const [x0, y0, x1, y1] = bbox([d.a, d.b]);
      if (x1 - x0 > 0.05 || y1 - y0 > 0.05) {
        const ids = layout.objects.filter((o) => o.position[0] >= x0 && o.position[0] <= x1 && o.position[1] >= y0 && o.position[1] <= y1).map((o) => o.id);
        ed.select(ids, e.shiftKey);
      }
      setCursor(null);
    }
    if (d.kind !== "pan" && d.kind !== "band") ed.endGesture();
    setGuides([]);
    setColliding(new Set());
  };

  const onDouble = () => {
    if (tool === "wall") finishWalls(false);
    if (tool === "zone" || tool === "area") finishPoly();
  };


  // ------------------------------------------------------------------------------------------- render
  const px = (m: number) => m * view.s;
  const lib = (o: LayoutObject) => (o.library_id ? library?.get(o.library_id) : undefined);
  const grid = (() => {
    const step = view.s > 60 ? 0.5 : view.s > 15 ? 1 : 5;
    const [wx0, wy1] = toWorld(view, 0, 0), [wx1, wy0] = toWorld(view, size.w, size.h);
    const lines: ReactNode[] = [];
    let k = 0;
    for (let x = Math.floor(wx0 / step) * step; x <= wx1 && k < 600; x += step, k++) {
      const sx = toScreen(view, [x, 0])[0];
      lines.push(<line key={`x${x}`} x1={sx} y1={0} x2={sx} y2={size.h} stroke="var(--plan-grid)" strokeWidth={Math.abs(x % (step * 5)) < 1e-6 ? 1.4 : 0.7} />);
    }
    for (let y = Math.floor(wy0 / step) * step; y <= wy1 && k < 1200; y += step, k++) {
      const sy = toScreen(view, [0, y])[1];
      lines.push(<line key={`y${y}`} x1={0} y1={sy} x2={size.w} y2={sy} stroke="var(--plan-grid)" strokeWidth={Math.abs(y % (step * 5)) < 1e-6 ? 1.4 : 0.7} />);
    }
    return lines;
  })();
  const u = layout.underlay;
  const showLabels = props.showLabels ?? true;
  const ghostItem = tool === "place" ? ed.placing : null;

  const fit = () => setView(fitView(fitBounds, size.w, size.h));
  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
    <button type="button" className="btn sm plan-fit" style={{ position: "absolute", right: 8, top: 8, zIndex: 3 }} onClick={fit} title="Zoom to fit"><Maximize2 />Fit</button>
    <svg ref={svg} className="plan-svg" onWheel={onWheel} onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp}
      onPointerCancel={onUp} onDoubleClick={onDouble} onContextMenu={(e) => e.preventDefault()}
      style={{ cursor: tool === "select" ? "default" : "crosshair" }}>
      {grid}
      {u && u.visible && props.underlayUrl && (
        <g transform={`translate(${view.tx},${view.ty}) scale(${view.s},${-view.s})`}>
          <image href={props.underlayUrl} width={u.width_px} height={u.height_px} opacity={u.opacity}
            transform={`matrix(${u.transform[0]},${u.transform[3]},${u.transform[1]},${u.transform[4]},${u.transform[2]},${u.transform[5]})`} />
        </g>
      )}
      {layout.rooms.map((r) => <path key={r.id} d={polyPath(view, r.polygon)} fill="var(--surface)" stroke="none" />)}
      {heatUrl && props.heat && (() => {
        const h = props.heat;
        const [sx, sy] = toScreen(view, [h.origin[0], h.origin[1] + h.rows * h.cell]);
        return <image href={heatUrl} x={sx} y={sy} width={px(h.cols * h.cell)} height={px(h.rows * h.cell)} opacity={0.7} style={{ imageRendering: "pixelated" }} preserveAspectRatio="none" />;
      })()}
      {layout.zones.map((z) => {
        const c = z.color || ZONE_COLORS[z.kind] || ZONE_COLORS.other;
        const sel = selSet.has(z.id);
        return <path key={z.id} d={polyPath(view, z.polygon)} fill={c} fillOpacity={0.14} stroke={sel ? C.sel : c} strokeWidth={sel ? 2 : 1} strokeDasharray="6 4" />;
      })}
      {props.cameras && <CameraCoverage cameras={props.cameras} view={view} />}
      {layout.stairs.map((s) => <path key={s.id} d={polyPath(view, s.polygon)} fill="none" stroke="var(--text-2)" strokeDasharray="2 3" />)}
      {props.ghost && props.ghost.layout.objects.map((o) => (
        <path key={`g${o.id}`} d={polyPath(view, footprint(o))} fill={props.ghost!.colors.get(o.id) || C.ghost} fillOpacity={0.12}
          stroke={props.ghost!.colors.get(o.id) || C.ghost} strokeDasharray="4 3" />
      ))}
      {layout.objects.map((o) => {
        const it = lib(o);
        const fill = props.diffColors?.get(o.id) || o.material?.color || it?.color || OBJECT_FALLBACK;
        const sel = selSet.has(o.id), bad = violating.has(o.id), lit = props.highlight?.includes(o.id) || props.occupied?.has(o.id);
        const fp = footprint(o);
        return (
          <g key={o.id}>
            <path d={polyPath(view, fp)} fill={fill} fillOpacity={o.category === "floor_finish" ? 0.35 : 0.75}
              stroke={sel ? C.sel : bad ? C.danger : lit ? C.warning : C.objStroke} strokeWidth={sel || bad || lit ? 2.2 : 0.8}
              strokeDasharray={o.scan_block ? "4 2" : undefined} />
            {it?.model?.startsWith("table_set") && view.s > 25 && <TableSetDetail o={o} table={it.attributes?.table as number[] | undefined} view={view} />}
            {o.locked && <circle cx={toScreen(view, o.position)[0]} cy={toScreen(view, o.position)[1]} r={3} fill="var(--text-2)" />}
          </g>
        );
      })}
      {layout.columns.map((c) => {
        const fp = footprint({ position: c.center, rotation: c.rotation, size: [c.size[0], c.size[1], 1], shape: c.shape === "round" ? "round" : "box" });
        return <path key={c.id} d={polyPath(view, fp)} fill="var(--wall)" stroke={selSet.has(c.id) ? C.sel : "none"} strokeWidth={2} />;
      })}
      {layout.walls.map((w) => (
        <g key={w.id}>
          {wallPieces(w, layout.openings).map((poly, i) => (
            <path key={i} d={polyPath(view, poly)} fill={w.kind === "glass" ? C.glass : "var(--wall)"} fillOpacity={w.kind === "glass" ? 0.7 : 1}
              stroke={selSet.has(w.id) ? C.sel : violating.has(w.id) ? C.danger : "none"} strokeWidth={2} />
          ))}
        </g>
      ))}
      {layout.openings.map((op) => {
        const w = layout.walls.find((x) => x.id === op.wall_id);
        if (!w) return null;
        const sel = selSet.has(op.id);
        const col = sel ? C.sel : op.is_exit ? C.exit : "var(--text-2)";
        if (op.kind === "window") {
          const [s0, s1] = openingInterval(op, w);
          const L = dist(w.a, w.b);
          const ux = (w.b[0] - w.a[0]) / L, uy = (w.b[1] - w.a[1]) / L;
          const a: Vec2 = [w.a[0] + ux * s0, w.a[1] + uy * s0], b: Vec2 = [w.a[0] + ux * s1, w.a[1] + uy * s1];
          return <path key={op.id} d={polyPath(view, [a, b], false)} stroke={sel ? C.sel : C.window} strokeWidth={Math.max(3, px(w.thickness) * 0.6)} />;
        }
        const sym = doorSymbol(op, w);
        return (
          <g key={op.id}>
            <path d={polyPath(view, sym.leaf, false)} stroke={col} strokeWidth={sel ? 2.5 : 1.5} />
            {op.kind === "door" && op.swing !== "sliding" && op.swing !== "none" && <path d={polyPath(view, sym.arc, false)} fill="none" stroke={col} strokeWidth={1} strokeDasharray="3 2" />}
          </g>
        );
      })}
      {layout.key_points.map((k) => {
        const [sx, sy] = toScreen(view, k.position);
        return (
          <g key={k.id}>
            <circle cx={sx} cy={sy} r={6} fill={C.guide} stroke={selSet.has(k.id) ? C.sel : C.handle} strokeWidth={2} />
          </g>
        );
      })}
      {showLabels && <PlanLabels layout={layout} view={view} />}
      {(props.routes || []).filter((r) => r.path).map((r, i) => (
        <path key={r.id} d={polyPath(view, r.path!, false)} fill="none" stroke={ROUTE_COLORS[i % ROUTE_COLORS.length]} strokeWidth={2.5} strokeDasharray="8 5" />
      ))}
      {(props.violations || []).filter((v) => v.location).slice(0, 300).map((v) => {
        const [sx, sy] = toScreen(view, v.location!);
        const c = v.severity === "error" ? C.danger : v.severity === "warning" ? C.warning : C.info;
        return (
          <g key={v.id} opacity={0.9}>
            {v.geometry?.map((g, i) => <path key={i} d={polyPath(view, g, g.length > 2)} fill={g.length > 2 ? c : "none"} fillOpacity={0.12} stroke={c} strokeWidth={2} />)}
            <circle cx={sx} cy={sy} r={5} fill={c} stroke={C.handle} strokeWidth={1.5}><title>{v.message}</title></circle>
          </g>
        );
      })}
      {(props.measures || []).map((m) => {
        const pts = m.points.map(([x, y]) => [x, y] as Vec2);
        const c = pts.reduce((a, p) => [a[0] + p[0] / pts.length, a[1] + p[1] / pts.length], [0, 0]) as Vec2;
        const [sx, sy] = toScreen(view, c);
        return (
          <g key={m.id}>
            <path d={polyPath(view, pts, m.kind === "area")} fill={m.kind === "area" ? C.measure : "none"} fillOpacity={0.1} stroke={C.measure} strokeWidth={2} />
            <text className="plan-label" x={sx} y={sy - 6} fontSize={12} textAnchor="middle" fill={C.measure} fontWeight={700}>{m.kind === "area" ? `${m.value.toFixed(2)} m²` : `${m.value.toFixed(2)} m`}</text>
          </g>
        );
      })}
      {(props.queues || []).filter((q) => q.line.length > 1).map((q) => <path key={q.zone_id} d={polyPath(view, q.line, false)} fill="none" stroke={C.queue} strokeWidth={3} strokeLinecap="round" strokeLinejoin="round" />)}
      {props.cameras && <CameraIcons cameras={props.cameras} view={view} showLabels={showLabels} onClick={props.onCameraClick} />}
      <AvatarLayer avatars={props.avatars} view={view} smoothing={props.avatarSmoothing ?? 0} trail={props.avatarTrail ?? 0} />
      {(props.alerts || []).filter((a) => a.x !== null && a.y !== null).map((a) => {
        const [sx, sy] = toScreen(view, [a.x!, a.y!]);
        return <g key={a.id}><path d={`M${sx} ${sy - 16}l8 14h-16z`} fill={a.severity === "critical" ? C.danger : C.warning} stroke={C.handle} strokeWidth={1.2} strokeLinejoin="round" /><title>{a.message}</title></g>;
      })}
      {(props.comments || []).filter((c) => c.anchor?.x !== undefined).map((c) => {
        const [sx, sy] = toScreen(view, [c.anchor!.x!, c.anchor!.y!]);
        return (
          <g key={c.id}>
            <circle cx={sx} cy={sy} r={9} fill={c.resolved ? C.ghost : C.flow} stroke={C.handle} strokeWidth={1.5} />
            <path d={`M${sx - 4} ${sy - 3.5}h8a1.5 1.5 0 0 1 1.5 1.5v3.5a1.5 1.5 0 0 1-1.5 1.5h-4l-2.5 2v-2h-1.5a1.5 1.5 0 0 1-1.5-1.5v-3.5a1.5 1.5 0 0 1 1.5-1.5z`} fill="#FFFFFF" />
            <title>{`${c.author}: ${c.body}`}</title>
          </g>
        );
      })}
      {guides.map((g, i) => <path key={i} d={polyPath(view, [g.a, g.b], false)} stroke={C.guide} strokeWidth={1} strokeDasharray="4 3" />)}
      {editable && single && !single.locked && (() => {
        const fp = footprint({ ...single, shape: "box" });
        const [sx, sy] = toScreen(view, single.position);
        const top = rot([0, single.size[1] / 2 + 0.4], single.rotation);
        const [rx, ry] = toScreen(view, [single.position[0] + top[0], single.position[1] + top[1]]);
        const corners: [number, number][] = [[-1, -1], [1, -1], [1, 1], [-1, 1]];
        return (
          <g>
            <line x1={sx} y1={sy} x2={rx} y2={ry} stroke={C.sel} strokeWidth={1} />
            <circle data-handle="rot" cx={rx} cy={ry} r={HANDLE} fill={C.handle} stroke={C.sel} strokeWidth={2} style={{ cursor: "grab" }} />
            {corners.map(([cx, cy], i) => {
              const [hx, hy] = toScreen(view, fp[i]);
              return <rect key={i} data-handle={`${cx},${cy}`} x={hx - HANDLE / 2 - 1} y={hy - HANDLE / 2 - 1} width={HANDLE + 2} height={HANDLE + 2} rx={2} fill={C.handle} stroke={C.sel} strokeWidth={2} style={{ cursor: "nwse-resize" }} />;
            })}
          </g>
        );
      })()}
      {editable && selection.map((id) => layout.walls.find((w) => w.id === id)).filter(Boolean).map((w) => (
        <g key={`we${w!.id}`}>
          {(["a", "b"] as const).map((end) => {
            const [hx, hy] = toScreen(view, w![end]);
            return <circle key={end} data-wallend={`${w!.id}:${end}`} cx={hx} cy={hy} r={HANDLE} fill={C.handle} stroke={C.sel} strokeWidth={2} style={{ cursor: "move" }} />;
          })}
        </g>
      ))}
      {drag.current?.kind === "band" && (() => {
        const d = drag.current;
        const a = toScreen(view, d.a), b = toScreen(view, d.b);
        return <rect x={Math.min(a[0], b[0])} y={Math.min(a[1], b[1])} width={Math.abs(a[0] - b[0])} height={Math.abs(a[1] - b[1])} fill={C.sel} fillOpacity={0.08} stroke={C.sel} strokeDasharray="4 3" />;
      })()}
      {draft.length > 0 && cursor && (
        <g>
          <path d={polyPath(view, [...draft, tool === "wall" ? angleSnap(draft[draft.length - 1], snapPt(cursor), false) : snapPt(cursor, tool !== "zone")], false)}
            fill={tool === "zone" || tool === "area" ? C.sel : "none"} fillOpacity={0.08} stroke={C.sel} strokeWidth={tool === "wall" ? Math.max(2, px(0.15)) : 2} strokeOpacity={0.7} />
          {tool === "wall" && (() => {
            const last = draft[draft.length - 1];
            const q = angleSnap(last, snapPt(cursor), false);
            const [sx, sy] = toScreen(view, q);
            return <text className="plan-label" x={sx + 10} y={sy - 10} fontSize={12} fill={C.sel} fontWeight={700}>{dist(last, q).toFixed(2)} m</text>;
          })()}
        </g>
      )}
      {ghostItem && cursor && (
        <path d={polyPath(view, footprint({ position: cursor, rotation: ghostRot, size: ghostItem.size, shape: ghostItem.shape }))}
          fill={ghostItem.color} fillOpacity={0.4} stroke={C.sel} strokeDasharray="4 3" style={{ pointerEvents: "none" }} />
      )}
      {props.overlay?.(view)}
      <ScaleBar view={view} h={size.h} />
    </svg>
    </div>
  );
}

function TableSetDetail({ o, table, view }: { o: LayoutObject; table?: number[]; view: View }) {
  // the table top inside the set footprint (chairs fill the rest)
  const t = table || null;
  const tw = t ? t[0] : o.size[0] - 0.9, td = t ? t[1] : o.size[1] - 0.9;
  if (tw <= 0 || td <= 0) return null;
  const fp = footprint({ position: o.position, rotation: o.rotation, size: [tw, td, 1], shape: o.shape });
  return <path d={polyPath(view, fp)} fill={C.tableTop} fillOpacity={0.6} stroke={C.objStroke} strokeWidth={0.8} style={{ pointerEvents: "none" }} />;
}

function ScaleBar({ view, h }: { view: View; h: number }) {
  const target = 120 / view.s;
  const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100];
  const m = steps.find((s) => s >= target) || 100;
  const w = m * view.s;
  return (
    <g transform={`translate(12 ${h - 18})`} style={{ pointerEvents: "none" }}>
      <rect x={0} y={-4} width={w} height={6} fill="var(--text)" opacity={0.75} />
      <rect x={w / 2} y={-4} width={w / 2} height={6} fill="var(--surface)" stroke="var(--text)" strokeWidth={0.5} />
      <text x={w + 6} y={2} fontSize={11} fill="var(--text)">{m} m</text>
    </g>
  );
}

const prefersReducedMotion = () =>
  typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/**
 * Names on the plan (key points, entrances, zones, then objects), without overlaps: when two would collide the more
 * important one stays, so stacked names never print on top of each other.
 */
function PlanLabels({ layout, view }: { layout: Layout; view: View }) {
  type Item = PlanLabel & { fill: string; weight: number };
  const items: Item[] = [];
  for (const k of layout.key_points) {
    const [sx, sy] = toScreen(view, k.position);
    items.push({ key: `k${k.id}`, text: k.name, x: sx + 9, y: sy + 4, fontSize: 11, anchor: "start", fill: "var(--text)", weight: 500 });
  }
  for (const op of layout.openings) {
    const w = op.is_entrance && op.kind !== "window" ? layout.walls.find((x) => x.id === op.wall_id) : null;
    if (!w) continue;
    const [sx, sy] = toScreen(view, doorSymbol(op, w).leaf[0]);
    items.push({ key: `e${op.id}`, text: "Entrance", x: sx + 4, y: sy - 4, fontSize: 11, anchor: "start", fill: C.exit, weight: 600 });
  }
  for (const z of layout.zones) {
    const c = z.polygon.reduce((a, p) => [a[0] + p[0] / z.polygon.length, a[1] + p[1] / z.polygon.length], [0, 0]);
    const [sx, sy] = toScreen(view, c as Vec2);
    items.push({ key: `z${z.id}`, text: z.name, x: sx, y: sy, fontSize: 11, anchor: "middle", fill: labelColor(z.color || ZONE_COLORS[z.kind] || ZONE_COLORS.other), weight: 650 });
  }
  if (view.s > 18) {
    for (const o of layout.objects) {
      if (!o.label || Math.max(o.size[0], o.size[1]) * view.s <= 40) continue;
      const [sx, sy] = toScreen(view, o.position);
      items.push({ key: `o${o.id}`, text: o.label, x: sx, y: sy, fontSize: 10, anchor: "middle", fill: "var(--text)", weight: 500 });
    }
  }
  return (
    <g className="plan-labels" style={{ pointerEvents: "none" }}>
      {placeLabels(items).map((l) => (
        <text key={l.key} className="plan-label" x={l.x} y={l.y} fontSize={l.fontSize} textAnchor={l.anchor} fill={l.fill} fontWeight={l.weight}>{l.text}</text>
      ))}
    </g>
  );
}

/**
 * Live people as glowing dots (customer orange, staff teal) with optional smoothing between snapshots and short
 * fading trails. Animates with requestAnimationFrame only while something moves, and re-renders only this layer.
 */
const AvatarLayer = memo(function AvatarLayer({ avatars, view, smoothing, trail }: {
  avatars?: Avatar[]; view: View; smoothing: number; trail: number;
}) {
  const reduce = useMemo(prefersReducedMotion, []);
  const smoothMs = reduce ? 0 : Math.max(0, smoothing);
  const trailMs = Math.max(0, trail) * 1000;
  const animated = smoothMs > 0 || trailMs > 0;
  const latest = useRef(avatars);
  latest.current = avatars;
  const motion = useRef<AvatarMotion | null>(null);
  const kick = useRef<() => void>(() => {});
  const [frame, setFrame] = useState<MotionFrame | null>(null);

  useEffect(() => {
    if (!animated) {
      motion.current = null;
      setFrame(null);
      return;
    }
    const m = new AvatarMotion(smoothMs, trailMs, reduce ? 0 : 300);
    motion.current = m;
    let raf = 0;
    let last = 0;
    const loop = (ts: number) => {
      raf = 0;
      const now = performance.now();
      if (ts - last >= 32) { // ~30 fps is plenty for people walking
        last = ts;
        setFrame(m.frame(now));
      }
      if (m.busy(now)) raf = requestAnimationFrame(loop);
      else setFrame(m.frame(now));
    };
    kick.current = () => {
      if (!raf) raf = requestAnimationFrame(loop);
    };
    m.update(latest.current ?? [], performance.now());
    kick.current();
    return () => {
      cancelAnimationFrame(raf);
      kick.current = () => {};
    };
  }, [animated, smoothMs, trailMs, reduce]);

  useEffect(() => {
    if (!motion.current) return;
    motion.current.update(avatars ?? [], performance.now());
    kick.current();
  }, [avatars]);

  const r = Math.max(4, view.s * 0.22);
  const list = animated ? frame?.avatars ?? [] : (avatars ?? []).map((a) => ({ ...a, opacity: 1 }));
  return (
    <g className="plan-avatars" style={{ pointerEvents: "none" }}>
      {animated && frame?.trails.map((t) => {
        const color = AVATAR_COLORS[t.role] ?? AVATAR_COLORS.unknown;
        const pts = t.points.map((p) => toScreen(view, p));
        return (
          <g key={`t${t.id}`} stroke={color} strokeLinecap="round" fill="none">
            {pts.slice(1).map((p, i) => {
              const k = 1 - (t.ages[i] + t.ages[i + 1]) / 2;
              return <line key={i} x1={pts[i][0]} y1={pts[i][1]} x2={p[0]} y2={p[1]} strokeOpacity={0.75 * k} strokeWidth={Math.max(2, r * (0.4 + 0.6 * k))} />;
            })}
          </g>
        );
      })}
      {list.map((a) => {
        const [sx, sy] = toScreen(view, [a.x, a.y]);
        const color = AVATAR_COLORS[a.role] ?? AVATAR_COLORS.unknown;
        return (
          <g key={a.id} opacity={a.opacity}>
            <circle cx={sx} cy={sy} r={r * 2.3} fill={color} fillOpacity={0.14} />
            <circle cx={sx} cy={sy} r={r * 1.45} fill={color} fillOpacity={0.22} />
            <circle cx={sx} cy={sy} r={r} fill={color} stroke={C.handle} strokeWidth={1.6} />
          </g>
        );
      })}
    </g>
  );
});

/** The floor polygon the camera sees, plus a soft wedge from the camera to the nearest part of it. */
function CameraCoverage({ cameras, view }: { cameras: PlanCamera[]; view: View }) {
  return (
    <g className="plan-coverage" style={{ pointerEvents: "none" }}>
      {cameras.filter((c) => c.coverage && c.coverage.length >= 3).map((c) => {
        const poly = c.coverage!;
        let wedge: Vec2[] | null = null;
        if (c.position) {
          // the two polygon corners closest to the camera make the near edge of the wedge
          const near = poly.map((p, i) => ({ i, d: dist(p, c.position!) })).sort((a, b) => a.d - b.d).slice(0, 2).map((x) => x.i).sort((a, b) => a - b);
          wedge = [c.position, poly[near[0]], poly[near[1]]];
        }
        const strong = c.active || c.live;
        return (
          <g key={c.id}>
            {wedge && <path d={polyPath(view, wedge)} fill={C.cameraFill} stroke="none" />}
            <path d={polyPath(view, poly)} fill={C.cameraFill} fillOpacity={c.active ? 2.2 : 1}
              stroke={C.camera} strokeOpacity={strong ? 0.95 : 0.6} strokeWidth={c.active ? 2 : 1.4} strokeDasharray={c.live || c.active ? undefined : "5 4"} strokeLinejoin="round" />
          </g>
        );
      })}
    </g>
  );
}

/** Camera icons (and names) where the cameras hang. */
function CameraIcons({ cameras, view, showLabels, onClick }: {
  cameras: PlanCamera[]; view: View; showLabels: boolean; onClick?: (id: string) => void;
}) {
  return (
    <g className="plan-cameras">
      {cameras.filter((c) => c.position).map((c) => {
        const [sx, sy] = toScreen(view, c.position!);
        return (
          <g key={c.id} className={c.live ? "plan-cam live" : "plan-cam"} transform={`translate(${sx.toFixed(1)} ${sy.toFixed(1)})`}
            style={{ cursor: onClick ? "pointer" : undefined }}
            onPointerDown={onClick ? (e) => { e.stopPropagation(); onClick(c.id); } : undefined}>
            <title>{c.name ? `${c.name}${c.live ? " · live" : ""}` : "Camera"}</title>
            {c.live && <circle className="plan-cam-pulse" r={13} fill="none" stroke={C.camera} strokeWidth={2} />}
            <circle r={c.active ? 14 : 12} fill={C.camera} stroke={C.handle} strokeWidth={2} />
            <Cctv x={-7} y={-7} width={14} height={14} color="#FFFFFF" strokeWidth={2} aria-hidden="true" />
            {showLabels && c.name && view.s > 14 && (
              <text className="plan-label" y={27} fontSize={11} fontWeight={650} textAnchor="middle" fill="var(--text)" style={{ pointerEvents: "none" }}>{c.name}</text>
            )}
          </g>
        );
      })}
    </g>
  );
}
