/** Plain-language helpers for the scenario form (backend app/sim/schemas.py: Distribution, DemandProfile). */

export type DistKind = "fixed" | "exponential" | "normal" | "lognormal" | "triangular" | "uniform";
export type DistParam = "value" | "mean" | "sd" | "low" | "mode" | "high";

export interface Dist {
  kind: DistKind;
  unit?: string;
  cap?: number | null;
  value?: number | null;
  mean?: number | null;
  sd?: number | null;
  low?: number | null;
  mode?: number | null;
  high?: number | null;
}

export const DIST_PARAMS: Record<DistKind, DistParam[]> = {
  fixed: ["value"],
  exponential: ["mean"],
  normal: ["mean", "sd"],
  lognormal: ["mean", "sd"],
  triangular: ["low", "mode", "high"],
  uniform: ["low", "high"],
};

export const DIST_KIND_LABEL: Record<DistKind, string> = {
  fixed: "Always the same",
  uniform: "Anywhere in a range",
  triangular: "A range, with a most likely value",
  normal: "Around an average",
  lognormal: "Mostly average, a few much longer",
  exponential: "Mostly short, sometimes long",
};

export const PARAM_LABEL: Record<DistParam, string> = {
  value: "Value", mean: "Average", sd: "Spread", low: "From", mode: "Most often", high: "To",
};

const UNIT_TEXT: Record<string, string> = { s: "s", min: "min", count: "", "m/s": "m/s" };

const g = (v: number | null | undefined) => (v === null || v === undefined || !Number.isFinite(v) ? "?" : String(Number(v.toFixed(3))));

/** "45–90 s", "about 35 min (± 15)", "5–15 min, most often 10" — like the backend's Distribution.describe(). */
export function describeDist(d: Dist): string {
  const u = UNIT_TEXT[d.unit ?? "s"] ?? d.unit ?? "";
  const us = u ? ` ${u}` : "";
  let text: string;
  switch (d.kind) {
    case "fixed":
      text = `always ${g(d.value)}${us}`;
      break;
    case "exponential":
      text = `about ${g(d.mean)}${us} on average`;
      break;
    case "normal":
    case "lognormal":
      text = `about ${g(d.mean)}${us} (± ${g(d.sd)})`;
      break;
    case "triangular":
      text = `${g(d.low)}–${g(d.high)}${us}, most often ${g(d.mode)}`;
      break;
    default:
      text = `${g(d.low)}–${g(d.high)}${us}`;
  }
  if (d.cap !== null && d.cap !== undefined) text += `, at most ${g(d.cap)}${us}`;
  return text;
}

/**
 * Switch a distribution to another kind, keeping its scale: the new parameters are derived from the old average
 * (spread 30 % of it, range ±30 %), so "uniform 45–90 s" becomes "normal, mean 67.5 s".
 */
export function switchDistKind(d: Dist, kind: DistKind): Dist {
  const avg = d.mean ?? d.value ?? d.mode ?? ((d.low ?? 0) + (d.high ?? 0)) / 2;
  const next: Dist = { kind, unit: d.unit, cap: d.cap ?? null, value: null, mean: null, sd: null, low: null, mode: null, high: null };
  const r = (v: number) => Number(v.toFixed(3));
  for (const p of DIST_PARAMS[kind]) {
    next[p] = r(p === "sd" ? Math.max(avg * 0.3, 0.1) : p === "low" ? avg * 0.7 : p === "high" ? avg * 1.3 : avg);
  }
  return next;
}

/** Human names for service-time keys of the built-in templates (unknown keys fall back to their words). */
const SERVICE_LABEL: Record<string, string> = {
  order: "Ordering and paying",
  prep: "Making the order",
  dwell: "Time at the table",
  patience: "Patience in the queue",
  table_order: "Order taken at the table",
  browse: "Browsing",
  pick: "Picking",
  items: "Items per basket",
  shelves: "Shelves visited",
  scan: "Scanning at a staffed lane",
  pay: "Paying at a staffed lane",
  self_scan: "Scanning at self-checkout",
  self_pay: "Paying at self-checkout",
  checkin: "Check-in at the desk",
  lines: "Lines per order",
  pack: "Packing an order",
  pack_line: "Packing per line",
};

export const words = (key: string) => {
  const s = key.replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
};

export const serviceLabel = (key: string) => SERVICE_LABEL[key] ?? words(key);

export interface ParamSpec { label: string; hint?: string; suffix?: string; options?: [string, string][]; step?: number; min?: number; max?: number }

/** Template parameters in plain words (backend app/sim/templates/*Params). */
export const PARAMS: Record<string, ParamSpec> = {
  service_mode: { label: "How people order", options: [["counter", "At the counter"], ["table", "Waiters at the table"]] },
  takeaway_share: { label: "Share taking away", hint: "0 to 1 — 0.3 means 30 % of groups leave with their order.", step: 0.05, min: 0, max: 1 },
  balk_queue_length: { label: "Skip the queue when longer than", suffix: "people", step: 1, min: 0 },
  orders_per_barista: { label: "Orders a barista makes at once", step: 1, min: 1, max: 10 },
  extra_person_order_s: { label: "Extra ordering time per extra person", suffix: "s", min: 0 },
  extra_person_prep_s: { label: "Extra prep time per extra person", suffix: "s", min: 0 },
  share_min_table_seats: { label: "Share a table when it has at least", suffix: "seats", step: 1, min: 1 },
  wait_for_table_min: { label: "Wait for a free table up to", suffix: "min", min: 0 },
  deliver_s: { label: "Handing over an order", suffix: "s", min: 0 },
  queue_mode: { label: "Checkout queue", options: [["per_lane", "A line per lane"], ["single", "One shared snake line"]] },
  self_checkout_max_items: { label: "Self-checkout item limit", suffix: "items", step: 1, min: 0 },
  balk_people_per_lane: { label: "Skip checkout when more people per lane than", step: 0.5, min: 0 },
  seating: { label: "Seating", options: [["free", "Free seating"], ["assigned", "Assigned tables"]] },
  max_staff_per_desk: { label: "Staff per registration desk (max)", step: 1, min: 1 },
  seated_target_pct: { label: "Target share seated", suffix: "%", min: 1, max: 100 },
  batch_size: { label: "Orders per picking trip", step: 1, min: 1 },
};

/** "As-built" stays as is; another baseline option gets " (as-built)" so people know which plan is the real one. */
export function optionLabel(o: { name: string; is_baseline?: boolean }): string {
  return o.is_baseline && !/as[\s-]?built/i.test(o.name) ? `${o.name} (as-built)` : o.name;
}

/** Demand window shapes. */
export const SHAPES: [string, string][] = [
  ["uniform", "Evenly spread"],
  ["normal", "Mostly in the middle"],
  ["front_loaded", "Mostly early"],
  ["back_loaded", "Mostly late"],
];
