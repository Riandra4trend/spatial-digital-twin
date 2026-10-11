export const fmtNum = (v: number | null | undefined, digits = 1) =>
  v === null || v === undefined || !Number.isFinite(v) ? "–" : v.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits });

export const fmtInt = (v: number | null | undefined) => (v === null || v === undefined ? "–" : Math.round(v).toLocaleString());

export const fmtPct = (v: number | null | undefined, digits = 0) =>
  v === null || v === undefined || !Number.isFinite(v) ? "–" : `${(v * 100).toFixed(digits)}%`;

export const fmtArea = (v: number | null | undefined) => (v === null || v === undefined ? "–" : `${v.toFixed(1)} m²`);

/** ISO date-times without a zone designator ("2026-10-06T16:37:00.27305"); SQLite drops the zone. */
const NAIVE_ISO = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/;

/**
 * Parses an API timestamp. Timestamps without a time zone are UTC (the backend stores UTC), so they are never
 * read as local time. Returns null for empty or invalid input.
 */
export function parseApiDate(v: string | number | Date | null | undefined): Date | null {
  if (v === null || v === undefined || v === "") return null;
  if (v instanceof Date) return Number.isNaN(v.getTime()) ? null : v;
  if (typeof v === "number") return Number.isFinite(v) ? new Date(v) : null;
  const s = v.trim();
  const d = new Date(NAIVE_ISO.test(s) ? `${s.replace(" ", "T")}Z` : s);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtDate(iso: string | number | Date | null | undefined): string {
  const d = parseApiDate(iso);
  if (!d) return "–";
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function fmtTime(iso: string | number | Date | null | undefined): string {
  const d = parseApiDate(iso);
  return d ? d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "–";
}

/** "just now", "5 min ago", "3 h ago", "2 days ago", "in 10 min"; older than a week shows the date. */
export function fmtAgo(iso: string | number | Date | null | undefined, now: number = Date.now()): string {
  const d = parseApiDate(iso);
  if (!d) return "–";
  const s = (now - d.getTime()) / 1000;
  const a = Math.abs(s);
  const rel = (text: string) => (s < 0 ? `in ${text}` : `${text} ago`);
  if (a < 60) return "just now";
  if (a < 3600) return rel(`${Math.floor(a / 60)} min`);
  if (a < 86400) return rel(`${Math.floor(a / 3600)} h`);
  if (a < 7 * 86400) {
    const days = Math.floor(a / 86400);
    if (days === 1) return s < 0 ? "tomorrow" : "yesterday";
    return rel(`${days} days`);
  }
  return fmtDate(d);
}

/** Durations: "0.8 s", "42 s", "3 min 05 s", "1 h 20 min". */
export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "–";
  if (seconds < 10) return `${seconds.toFixed(1)} s`;
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const sec = total % 60;
  if (h > 0) return `${h} h ${String(m).padStart(2, "0")} min`;
  return `${m} min ${String(sec).padStart(2, "0")} s`;
}

export function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

/** "1 photo" / "38 photos". */
export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

export const SPACE_TYPE_LABEL: Record<string, string> = {
  cafe: "Café", restaurant: "Restaurant", retail: "Retail store", warehouse: "Warehouse / DC", event: "Event venue",
  office: "Office", lobby: "Hotel lobby / atrium", showroom: "Showroom", other: "Other",
};

export const RULE_LABEL: Record<string, string> = {
  collision: "Collision", wall_collision: "Into a wall", outside_floor: "Outside the floor", aisle: "Aisle too narrow",
  wall_gap: "Narrow gap", door_clearance: "Door blocked", exit_clearance: "Fire exit blocked", wheelchair_route: "Wheelchair route",
  accessible_share: "Accessible seating", no_entrance: "No entrance", no_exit: "No exit", trapped: "No route to exit",
  exit_distance: "Exit too far", capacity: "Over capacity", occupant_load: "Occupant load", two_exits: "Second exit",
  floor_outline: "Floor outline",
};
