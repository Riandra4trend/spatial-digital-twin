import type { HeatGrid, KpiRange } from "../api/types";

/** Shapes of `SimulationRun.results` that the results view reads (backend app/sim/schemas.py). */
export interface SeriesBand { label: string; unit: string; minutes: number[]; clock: string[]; median: number[]; p10: number[]; p90: number[] }
export interface Hotspot {
  x: number; y: number; peak_density: number; los: string; kind: "walkway" | "standing"; minute?: number | null; clock?: string | null;
  near?: string | null; congested_minutes?: number; p10?: number | null; p90?: number | null; seeds_congested?: number | null;
}
export interface ComparisonRow {
  label: string; unit: string; higher_is_better: boolean | null; baseline: number | null; scenario: number | null;
  delta: number | null; delta_pct: number | null; direction: "better" | "worse" | "changed" | "same" | "n/a"; significant: boolean;
}
export interface Comparison {
  baseline?: { name?: string | null }; scenario?: { name?: string | null };
  kpis: Record<string, ComparisonRow>; headline?: string[]; notes?: string[];
}
export interface Evacuation {
  engine?: string; occupants: number; evacuation_s: number | null; model?: string; warnings?: string[];
  exits?: { exit: string; occupants: number; clear_width_m?: number; max_travel_m?: number; done_s?: number }[];
}
export interface SimResults {
  template: string; template_name?: string; scenario_name?: string | null; seeds?: number[]; duration_min?: number; warmup_min?: number;
  start_time?: string; kpis: Record<string, KpiRange>; timeseries?: Record<string, SeriesBand>; hotspots?: Hotspot[];
  heatmap?: (HeatGrid & { unit?: string; standing?: number[] | null }) | null; warnings?: string[]; assumptions?: string[];
  evacuation?: Evacuation | null; comparison?: Comparison | null;
}

// ------------------------------------------------------------------------------------------------ headline KPIs

const HEADLINE: Record<string, string[]> = {
  cafe_service: ["throughput_per_h", "avg_wait_min", "max_queue_len", "lost_total"],
  retail_checkout: ["transactions_per_h", "avg_wait_min", "max_queue_len", "lost_total"],
  event_arrival: ["time_to_target_seated_min", "avg_wait_min", "max_queue_len", "unseated_guests"],
  warehouse_picking: ["throughput_per_h", "cycle_time_avg_min", "walk_m_per_order", "avg_wait_min"],
};
const FALLBACK = ["throughput_per_h", "avg_wait_min", "max_queue_len", "lost_total", "peak_occupancy", "avg_dwell_min"];

const has = (kpis: Record<string, KpiRange>, k: string) => !!kpis[k] && kpis[k].median !== null && kpis[k].median !== undefined;

/** The (up to) `n` KPIs shown as big tiles: the template's own picks, then common ones, then whatever exists. */
export function pickHeadline(template: string | null | undefined, kpis: Record<string, KpiRange>, n = 4): string[] {
  const out: string[] = [];
  for (const k of [...(HEADLINE[template ?? ""] ?? []), ...FALLBACK, ...Object.keys(kpis)]) {
    if (out.length >= n) break;
    if (has(kpis, k) && !out.includes(k)) out.push(k);
  }
  return out;
}

// ------------------------------------------------------------------------------------------------ groups

export type KpiGroupId = "flow" | "waiting" | "lost" | "occupancy" | "visit" | "staff" | "walking" | "crowding" | "other";

const GROUPS: { id: KpiGroupId; title: string; test: (k: string) => boolean }[] = [
  { id: "flow", title: "Throughput", test: (k) => /^(throughput_per_h|served|arrivals|transactions_per_h|lines_per_h|orders_completed|seated_guests)$/.test(k) },
  { id: "lost", title: "Lost & unserved", test: (k) => /^(lost_|unseated)/.test(k) },
  { id: "waiting", title: "Waiting & queues", test: (k) => /(wait|queue|cycle_time|backlog|time_to_|last_seated)/.test(k) },
  { id: "occupancy", title: "Occupancy", test: (k) => /(occupancy|seated|^seat_)/.test(k) },
  { id: "visit", title: "Visits", test: (k) => /(dwell|browse|basket|self_checkout_share)/.test(k) },
  { id: "staff", title: "Staff", test: (k) => /^(utilization_|staff_)/.test(k) },
  { id: "walking", title: "Walking", test: (k) => /^walk_/.test(k) },
  { id: "crowding", title: "Crowding", test: (k) => /density/.test(k) },
];

export interface KpiGroup { id: KpiGroupId; title: string; keys: string[] }

/** The remaining KPIs (not in `exclude`, with a value) grouped by theme, groups and KPIs in a stable order. */
export function groupKpis(kpis: Record<string, KpiRange>, exclude: readonly string[] = []): KpiGroup[] {
  const groups = new Map<KpiGroupId, KpiGroup>();
  for (const k of Object.keys(kpis)) {
    if (exclude.includes(k) || !has(kpis, k)) continue;
    const g = GROUPS.find((x) => x.test(k)) ?? { id: "other" as const, title: "Other" };
    if (!groups.has(g.id)) groups.set(g.id, { id: g.id, title: g.title, keys: [] });
    groups.get(g.id)!.keys.push(k);
  }
  const order: KpiGroupId[] = [...GROUPS.map((g) => g.id), "other"];
  return order.filter((id) => groups.has(id)).map((id) => groups.get(id)!);
}

// ------------------------------------------------------------------------------------------------ formatting

const COUNT_UNITS = new Set(["people", "orders", "items", "baskets", "lines", "guests"]);

/** Decimals for a KPI value: whole counts without decimals, densities with 2, small values with 1. */
export function kpiDigits(v: number, unit: string): number {
  const a = Math.abs(v);
  if (unit === "p/m²" || unit === "p/m2") return 2;
  if (COUNT_UNITS.has(unit) && Math.abs(v - Math.round(v)) < 1e-9) return 0;
  if (unit === "%") return a < 10 ? 1 : 0;
  if (a >= 100) return 0;
  if (a >= 10) return unit === "min" ? 1 : 0;
  return 1;
}

const nf = (v: number, d: number) => v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });

/** A KPI number without its unit ("39", "0.7", "3.70"); "–" when missing. */
export function fmtKpi(v: number | null | undefined, unit: string, digits?: number): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "–";
  return nf(v, digits ?? kpiDigits(v, unit));
}

/** "32.6–46.7"-style likely range, with the digits of the median. */
export function fmtRange(k: Pick<KpiRange, "p10" | "p90" | "median">, unit: string): string {
  if (k.p10 === null || k.p10 === undefined || k.p90 === null || k.p90 === undefined) return "–";
  const d = kpiDigits(k.median ?? k.p90, unit);
  return `${nf(k.p10, d)}–${nf(k.p90, d)}`;
}

/** Unit text after a value: "%" sticks to the number, others get a space. */
export const unitText = (unit: string) => (unit === "%" ? "%" : ` ${unit}`);

// ------------------------------------------------------------------------------------------------ comparison

export interface KpiDelta { text: string; tone: "ok" | "err" | "default"; title: string }

/** Change against the baseline scenario for one KPI, or null when there is nothing to show. */
export function kpiDelta(row: ComparisonRow | null | undefined): KpiDelta | null {
  if (!row || row.direction === "n/a") return null;
  if (row.direction === "same") return { text: "same", tone: "default", title: "Same as the baseline" };
  const pct = row.delta_pct;
  const text = pct === null ? (row.delta !== null ? `${row.delta > 0 ? "+" : "−"}${Math.abs(row.delta).toFixed(1)}` : "changed")
    : `${pct > 0 ? "+" : pct < 0 ? "−" : "±"}${Math.abs(pct) < 10 ? Math.abs(pct).toFixed(1) : Math.round(Math.abs(pct))} %`;
  const better = row.direction === "better";
  const worse = row.direction === "worse";
  const tone = row.significant && better ? "ok" : row.significant && worse ? "err" : "default";
  const title = !row.significant ? "Within the random variation between runs"
    : better ? "Clearly better than the baseline" : worse ? "Clearly worse than the baseline" : "Clearly different from the baseline";
  return { text, tone, title };
}

// ------------------------------------------------------------------------------------------------ insight

export interface Insight { tone: "warn" | "ok"; title: string; lines: string[] }

/** Warnings about how the run was computed (worker pools, truncation…), not about the place itself. */
const RUN_NOTE = /(worker|process ?pool|ran one after another|max_events|truncated|event limit)/i;

/** Splits the simulator's warnings into findings about the place and technical notes about the run. */
export function splitWarnings(warnings: readonly string[] | null | undefined): { findings: string[]; notes: string[] } {
  const all = (warnings ?? []).filter(Boolean);
  return { findings: all.filter((w) => !RUN_NOTE.test(w)), notes: all.filter((w) => RUN_NOTE.test(w)) };
}

/**
 * The callout above the KPIs: the simulator's own warnings (bottlenecks) when there are any; otherwise a plain
 * "nothing flagged" note with the numbers behind it (busiest staff role, share of people lost).
 */
export function insight(res: Pick<SimResults, "warnings" | "kpis">): Insight {
  const warnings = splitWarnings(res.warnings).findings;
  if (warnings.length) return { tone: "warn", title: warnings.length === 1 ? "One thing stands out" : "What stands out", lines: warnings };
  const lines: string[] = [];
  const util = Object.entries(res.kpis).filter(([k, v]) => k.startsWith("utilization_") && v.median !== null)
    .sort((a, b) => (b[1].median ?? 0) - (a[1].median ?? 0));
  if (util.length) {
    const [key, k] = util[0];
    lines.push(`Busiest staff: ${key.slice("utilization_".length).replace(/_/g, " ")} at ${Math.round(k.median ?? 0)} % of their time.`);
  }
  const lost = res.kpis.lost_pct;
  if (lost && lost.median !== null) lines.push(`${fmtKpi(lost.median, "%")} % of people left without being served.`);
  if (!lines.length) lines.push("The simulator flagged no bottleneck for this scenario.");
  return { tone: "ok", title: "No bottleneck flagged", lines };
}

// ------------------------------------------------------------------------------------------------ crowding

/** Fruin level of service in plain words, with a tone. */
export function losInfo(los: string): { label: string; tone: "ok" | "warn" | "err" } {
  switch (los) {
    case "A": return { label: "Free flow", tone: "ok" };
    case "B": return { label: "Comfortable", tone: "ok" };
    case "C": return { label: "Busy", tone: "ok" };
    case "D": return { label: "Crowded", tone: "warn" };
    case "E": return { label: "Very crowded", tone: "err" };
    case "F": return { label: "Jammed", tone: "err" };
    default: return { label: los, tone: "warn" };
  }
}

/** "07:00" + 180 min → "10:00" (wraps at midnight). */
export function clockAdd(start: string | null | undefined, minutes: number): string {
  const m = /^(\d{1,2}):(\d{2})$/.exec(start ?? "");
  const base = m ? Number(m[1]) * 60 + Number(m[2]) : 0;
  const total = ((Math.round(base + minutes) % 1440) + 1440) % 1440;
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}
