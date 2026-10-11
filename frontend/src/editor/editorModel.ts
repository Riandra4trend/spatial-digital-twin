// Pure helpers behind the editor, review, compare and shared pages (no React, no DOM), unit-tested in
// editorModel.test.ts.
import {
  AppWindow,
  DoorOpen,
  LandPlot,
  MapPin,
  MousePointer2,
  PenLine,
  Ruler,
  SquareDashed,
  type LucideIcon,
} from "lucide-react";

import type { Layout, Metrics } from "../api/types";
import { plural } from "../lib/format";
import type { Layers, Tool } from "../store/editor";

/** "dance_floor" → "Dance floor", "table" → "Table" (sentence case for kinds, categories and rule ids). */
export function sentence(s: string | null | undefined): string {
  const t = (s ?? "").replace(/_/g, " ").trim();
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
}

// ------------------------------------------------------------------------------------------- drawing tools

export interface ToolDef {
  id: Tool;
  label: string;
  /** Keyboard shortcut (a single letter) or "" when there is none. */
  key: string;
  /** One sentence for the tooltip. */
  hint: string;
  /** What to do while the tool is active (shown over the plan). */
  howTo: string;
  icon: LucideIcon;
}

export const TOOLS: ToolDef[] = [
  { id: "select", label: "Select", key: "V", icon: MousePointer2, hint: "Select, move, rotate and resize", howTo: "" },
  { id: "wall", label: "Wall", key: "W", icon: PenLine, hint: "Draw walls point by point",
    howTo: "Click to add corners · close the loop to make a room · Enter to finish" },
  { id: "door", label: "Door", key: "D", icon: DoorOpen, hint: "Add a door to a wall", howTo: "Click on a wall to add a door" },
  { id: "window", label: "Window", key: "", icon: AppWindow, hint: "Add a window to a wall", howTo: "Click on a wall to add a window" },
  { id: "zone", label: "Zone", key: "Z", icon: SquareDashed, hint: "Mark a zone such as seating or a queue",
    howTo: "Click the corners of the zone · double-click to finish" },
  { id: "keypoint", label: "Key point", key: "P", icon: MapPin, hint: "Mark an entrance, kitchen or stage for walking distances",
    howTo: "Click where the entrance, kitchen or stage is" },
  { id: "measure", label: "Measure", key: "M", icon: Ruler, hint: "Measure a distance", howTo: "Click two points to measure the distance" },
  { id: "area", label: "Area", key: "", icon: LandPlot, hint: "Measure an area", howTo: "Click the corners · double-click to finish" },
];

/** The tool bound to a plain key press ("w" → wall), or null. */
export function toolForKey(key: string): Tool | null {
  const k = key.toLowerCase();
  return TOOLS.find((t) => t.key && t.key.toLowerCase() === k)?.id ?? null;
}

// ------------------------------------------------------------------------------------------- issues

export type IssueTone = "ok" | "warn" | "err";

export interface IssueSummary {
  /** The worst severity present ("ok" when there is nothing to report). */
  tone: IssueTone;
  errors: number;
  warnings: number;
  /** Plain text, e.g. "1 error · 2 warnings" or "No issues". */
  label: string;
  /** One coloured segment per severity that is present ("1 error" = count 1 + word "error"). */
  parts: { tone: "err" | "warn"; text: string; count: number; word: string }[];
}

/** The toolbar issues chip: errors and warnings counted separately, with correct plurals. */
export function issueSummary(v: Pick<Metrics["violations"], "errors" | "warnings"> | null | undefined): IssueSummary | null {
  if (!v) return null;
  const errors = Math.max(0, Math.round(v.errors || 0));
  const warnings = Math.max(0, Math.round(v.warnings || 0));
  const parts: IssueSummary["parts"] = [];
  if (errors) parts.push({ tone: "err", text: plural(errors, "error"), count: errors, word: errors === 1 ? "error" : "errors" });
  if (warnings) parts.push({ tone: "warn", text: plural(warnings, "warning"), count: warnings, word: warnings === 1 ? "warning" : "warnings" });
  return {
    tone: errors ? "err" : warnings ? "warn" : "ok",
    errors,
    warnings,
    label: parts.length ? parts.map((p) => p.text).join(" · ") : "No issues",
    parts,
  };
}

const SEVERITY_RANK: Record<string, number> = { error: 0, warning: 1, info: 2 };

/** Groups violations by rule, worst severity first, then by size of the group. */
export function groupViolations<V extends { rule: string; severity: string }>(items: V[]): [string, V[]][] {
  const groups = new Map<string, V[]>();
  for (const v of items) groups.set(v.rule, [...(groups.get(v.rule) ?? []), v]);
  const worst = (list: V[]) => Math.min(...list.map((v) => SEVERITY_RANK[v.severity] ?? 3));
  return [...groups.entries()].sort((a, b) => worst(a[1]) - worst(b[1]) || b[1].length - a[1].length || a[0].localeCompare(b[0]));
}

// ------------------------------------------------------------------------------------------- layers

export type LayerKey = keyof Layers;

export interface LayerDef {
  key: LayerKey;
  label: string;
  /** Only shown when the twin has the matching data. */
  needs?: "splat" | "points" | "underlay";
}

/** Layers offered in the editor's Layers menu, in display order. */
export const LAYER_DEFS: LayerDef[] = [
  { key: "clean", label: "Clean 3D model" },
  { key: "photoreal", label: "Photoreal scan", needs: "splat" },
  { key: "points", label: "Point cloud", needs: "points" },
  { key: "underlay", label: "Floor-plan image", needs: "underlay" },
  { key: "zones", label: "Zones" },
  { key: "measurements", label: "Measurements" },
  { key: "violations", label: "Issue markers" },
  { key: "routes", label: "Walking routes" },
  { key: "ceiling", label: "Ceiling" },
];

export interface LayerAvailability { splat: boolean; points: boolean; underlay: boolean }

/** The layers that apply: photoreal and points only for scanned twins, the plan image only after an import. */
export function availableLayers(has: LayerAvailability): LayerDef[] {
  return LAYER_DEFS.filter((l) => !l.needs || has[l.needs]);
}

/** Which data layers a twin offers, from its signed asset URLs. */
export function twinLayerAvailability(assetUrls: Record<string, string> | null | undefined, layout?: Layout | null): LayerAvailability {
  const urls = assetUrls ?? {};
  return { splat: !!(urls.splat_web || urls.splat_noceiling), points: !!urls.points, underlay: !!layout?.underlay };
}

interface FloorPlanLike { image_url?: string | null; result?: { image?: { key?: string | null } | null } | null }

/**
 * Signed URL of the imported floor-plan image the layout uses as its underlay. The layout only stores the storage
 * key; the matching import (whose parse result carries the same key) has a signed `image_url`.
 */
export function underlayImageUrl(layout: Pick<Layout, "underlay"> | null | undefined, floorplans: FloorPlanLike[] | null | undefined): string | null {
  const key = layout?.underlay?.uri;
  if (!key || !floorplans) return null;
  return floorplans.find((f) => f.result?.image?.key === key && f.image_url)?.image_url ?? null;
}

// ------------------------------------------------------------------------------------------- compare

export type Better = "high" | "low" | null;
export type Verdict = "better" | "worse" | "same" | null;

export interface CompareRowResult {
  /** Indices holding the best value (ties included); empty when the values do not differ. */
  best: Set<number>;
  /** Difference to the first column (null for the first column and for missing values). */
  deltas: (number | null)[];
  /** Whether each column is better or worse than the first one. */
  verdicts: Verdict[];
}

const EPS = 1e-9;
const finite = (v: number | null | undefined): v is number => v !== null && v !== undefined && Number.isFinite(v);

/** Best values and deltas for one metric row of the compare table. */
export function compareRow(values: (number | null | undefined)[], better: Better): CompareRowResult {
  const nums = values.filter(finite);
  const best = new Set<number>();
  if (better && nums.length > 1) {
    const target = better === "high" ? Math.max(...nums) : Math.min(...nums);
    const differs = nums.some((v) => Math.abs(v - target) > EPS);
    if (differs) values.forEach((v, i) => finite(v) && Math.abs(v - target) <= EPS && best.add(i));
  }
  const first = values[0];
  const deltas = values.map((v, i) => (i > 0 && finite(v) && finite(first) ? v - first : null));
  const verdicts = deltas.map((d): Verdict => {
    if (d === null || !better) return null;
    if (Math.abs(d) <= EPS) return "same";
    return (better === "high" ? d > 0 : d < 0) ? "better" : "worse";
  });
  return { best, deltas, verdicts };
}

/** "+3", "−0.4 m", "+12 pts" (a real minus sign; zero is "±0"). `digits` and `unit` follow the metric. */
export function fmtDelta(d: number | null, digits = 0, unit = ""): string {
  if (d === null || !Number.isFinite(d)) return "";
  const r = Number(d.toFixed(digits));
  if (r === 0) return `±0${unit}`;
  const abs = Math.abs(r).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${r > 0 ? "+" : "−"}${abs}${unit}`;
}
