/** Axis helpers for the simulation charts (pure, unit-tested). */

export interface NiceScale { max: number; step: number; ticks: number[]; digits: number }

/** Decimals needed to print `step` exactly (0.25 → 2, 2.5 → 1, 5 → 0). */
export function stepDigits(step: number): number {
  for (let d = 0; d <= 6; d++) {
    const v = step * 10 ** d;
    if (Math.abs(v - Math.round(v)) < 1e-6 * Math.max(1, v)) return d;
  }
  return 6;
}

/**
 * A 0-based axis that covers `max` in about `count` steps of 1, 2, 2.5 or 5 × 10^k ("nice" numbers), so tick
 * labels read 0 · 10 · 20 · 30 instead of 0 · 9.4 · 18.8.
 */
export function niceScale(max: number, count = 4): NiceScale {
  if (!Number.isFinite(max) || max <= 0) return { max: 1, step: 1, ticks: [0, 1], digits: 0 };
  const raw = max / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * mag;
  const n = Math.max(1, Math.ceil(max / step - 1e-9));
  const digits = stepDigits(step);
  const ticks = Array.from({ length: n + 1 }, (_, i) => Number((i * step).toFixed(digits + 2)));
  return { max: ticks[ticks.length - 1], step, ticks, digits };
}

const CLOCK = /^(\d{1,2}):(\d{2})$/;

/** Minutes after midnight of an "HH:MM" label, or null. */
export function clockMinutes(label: string | null | undefined): number | null {
  const m = CLOCK.exec(label ?? "");
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

const INTERVALS = [5, 10, 15, 30, 60, 120, 180, 240, 360, 720];

/**
 * X-axis ticks for a per-minute series with clock labels: picks the smallest interval (5 min … 12 h) that keeps
 * at least `minGapPx` between labels at `widthPx`, and puts ticks on round clock times (08:00, 08:30…).
 */
export function timeTicks(clock: readonly string[], widthPx: number, minGapPx = 64): { index: number; label: string }[] {
  const n = clock.length;
  if (n < 2) return n === 1 ? [{ index: 0, label: clock[0] }] : [];
  const maxTicks = Math.max(2, Math.floor(widthPx / minGapPx));
  const span = n - 1;
  const interval = INTERVALS.find((iv) => span / iv <= maxTicks) ?? INTERVALS[INTERVALS.length - 1];
  const out: { index: number; label: string }[] = [];
  for (let i = 0; i < n; i++) {
    const m = clockMinutes(clock[i]);
    const aligned = m === null ? i % interval === 0 : m % interval === 0;
    if (aligned) out.push({ index: i, label: clock[i] });
  }
  return out.length ? out : [{ index: 0, label: clock[0] }];
}

/** Index of the largest finite value (first one on ties), or -1. */
export function peakIndex(values: readonly number[]): number {
  let best = -1;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (Number.isFinite(v) && (best < 0 || v > values[best])) best = i;
  }
  return best;
}

/** Index of the data point nearest to `x` (px) on a chart whose plot spans [left, right]. */
export function indexAt(x: number, left: number, right: number, n: number): number {
  if (n <= 1 || right <= left) return 0;
  const t = (x - left) / (right - left);
  return Math.min(n - 1, Math.max(0, Math.round(t * (n - 1))));
}

/**
 * Masonry without gaps: puts items (in order) into `n` columns, each into the currently shortest column, given
 * estimated heights. Returns the item indices per column.
 */
export function balanceColumns(heights: readonly number[], n: number): number[][] {
  const cols = Math.max(1, Math.min(Math.floor(n) || 1, heights.length || 1));
  const out: number[][] = Array.from({ length: cols }, () => []);
  const filled = new Array<number>(cols).fill(0);
  heights.forEach((h, i) => {
    let best = 0;
    for (let c = 1; c < cols; c++) if (filled[c] < filled[best] - 1e-9) best = c;
    out[best].push(i);
    filled[best] += h;
  });
  return out;
}
