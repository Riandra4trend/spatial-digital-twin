import { describe, expect, it } from "vitest";

import type { KpiRange } from "../api/types";
import { clockMinutes, indexAt, niceScale, peakIndex, stepDigits, timeTicks } from "./chartMath";
import { clockAdd, fmtKpi, fmtRange, groupKpis, insight, kpiDelta, kpiDigits, losInfo, pickHeadline, type ComparisonRow } from "./kpis";
import { describeDist, serviceLabel, switchDistKind } from "./scenario";

const k = (label: string, unit: string, median: number | null, p10 = median, p90 = median): KpiRange =>
  ({ label, unit, median, p10, p90, min: p10, max: p90, mean: median, higher_is_better: null, description: "" });

// Shape of a real cafe_service run on the demo café (shared team backend, 10 seeds).
const CAFE: Record<string, KpiRange> = {
  throughput_per_h: k("Throughput", "people/h", 39.1665, 32.567, 46.733),
  served: k("People served", "people", 117.5, 97.7, 140.2),
  arrivals: k("Arrivals", "people", 121, 97.8, 144.2),
  avg_wait_min: k("Average wait to order", "min", 0.66, 0.4319, 0.9919),
  max_queue_len: k("Longest queue", "people", 7.5, 5.9, 11),
  lost_total: k("People lost", "people", 8, 3.6, 18.1),
  lost_pct: k("People lost", "%", 6.8675, 3.0249, 13.3429),
  avg_dwell_min: k("Average time in venue", "min", 26.8525, 24.1619, 30.5705),
  walk_m_per_customer: k("Walking distance per person", "m", 18.491, 18.2884, 18.9708),
  peak_occupancy: k("Peak occupancy", "people", 35, 25.8, 40.1),
  lost_no_seat: k("Lost: no seat", "people", 8, 3.6, 16.3),
  order_ready_wait_min: k("Wait for the order", "min", 3.465, 3.376, 3.5678),
  utilization_cashier: k("Utilisation: cashier", "%", 44.945, 36.995, 49.708),
  utilization_barista: k("Utilisation: barista", "%", 28.175, 23.786, 31.952),
  seat_utilization_pct: k("Seat utilisation", "%", 40.145, 30.6573, 45.4245),
  peak_density_p_m2: k("Peak walkway density", "p/m²", 0.1646, 0.1433, 0.2012),
  unused: k("Not simulated", "people", null),
};

describe("pickHeadline", () => {
  it("uses the template's own picks", () => {
    expect(pickHeadline("cafe_service", CAFE)).toEqual(["throughput_per_h", "avg_wait_min", "max_queue_len", "lost_total"]);
  });

  it("falls back to common and then any KPIs with a value", () => {
    expect(pickHeadline("unknown_template", { foo: k("Foo", "m", 1), avg_wait_min: k("Wait", "min", 2), bar: k("Bar", "m", null) }))
      .toEqual(["avg_wait_min", "foo"]);
    expect(pickHeadline("event_arrival", { time_to_target_seated_min: k("T", "min", 30), avg_wait_min: k("W", "min", 2) }, 1))
      .toEqual(["time_to_target_seated_min"]);
  });
});

describe("groupKpis", () => {
  it("groups the remaining KPIs by theme and skips the headline and empty ones", () => {
    const groups = groupKpis(CAFE, pickHeadline("cafe_service", CAFE));
    const byId = Object.fromEntries(groups.map((g) => [g.id, g.keys]));
    expect(groups.map((g) => g.id)).toEqual(["flow", "lost", "waiting", "occupancy", "visit", "staff", "walking", "crowding"]);
    expect(byId.flow).toEqual(["served", "arrivals"]);
    expect(byId.lost).toEqual(["lost_pct", "lost_no_seat"]);
    expect(byId.waiting).toEqual(["order_ready_wait_min"]);
    expect(byId.occupancy).toEqual(["peak_occupancy", "seat_utilization_pct"]);
    expect(byId.staff).toEqual(["utilization_cashier", "utilization_barista"]);
    expect(groups.flatMap((g) => g.keys)).not.toContain("unused");
  });

  it("puts event and warehouse KPIs in sensible groups", () => {
    const g = groupKpis({
      seated_guests: k("Seated", "people", 280), unseated_guests: k("No seat", "people", 3), time_to_50pct_seated_min: k("Half", "min", 20),
      staff_walk_m_per_h: k("Waiter walking", "m/h", 900), backlog_end: k("Backlog", "orders", 2), avg_seated: k("Seated", "people", 40),
      mystery: k("?", "", 1),
    });
    expect(Object.fromEntries(g.map((x) => [x.id, x.keys]))).toEqual({
      flow: ["seated_guests"], lost: ["unseated_guests"], waiting: ["time_to_50pct_seated_min", "backlog_end"], occupancy: ["avg_seated"],
      staff: ["staff_walk_m_per_h"], other: ["mystery"],
    });
  });
});

describe("KPI formatting", () => {
  it("picks sensible decimals", () => {
    expect(kpiDigits(39.17, "people/h")).toBe(0);
    expect(kpiDigits(0.66, "min")).toBe(1);
    expect(kpiDigits(26.85, "min")).toBe(1);
    expect(kpiDigits(8, "people")).toBe(0);
    expect(kpiDigits(7.5, "people")).toBe(1);
    expect(kpiDigits(6.87, "%")).toBe(1);
    expect(kpiDigits(44.9, "%")).toBe(0);
    expect(kpiDigits(0.1646, "p/m²")).toBe(2);
    expect(kpiDigits(1250, "m/h")).toBe(0);
  });

  it("formats values and likely ranges", () => {
    expect(fmtKpi(39.1665, "people/h")).toBe("39");
    expect(fmtKpi(0.66, "min")).toBe("0.7");
    expect(fmtKpi(1250.4, "m/h")).toBe("1,250");
    expect(fmtKpi(null, "min")).toBe("–");
    expect(fmtRange(CAFE.throughput_per_h, "people/h")).toBe("33–47");
    expect(fmtRange(CAFE.max_queue_len, "people")).toBe("5.9–11.0");
    expect(fmtRange(CAFE.peak_density_p_m2, "p/m²")).toBe("0.14–0.20");
    expect(fmtRange({ median: 1, p10: null, p90: 2 }, "min")).toBe("–");
  });
});

describe("kpiDelta", () => {
  const row = (over: Partial<ComparisonRow>): ComparisonRow => ({
    label: "Wait", unit: "min", higher_is_better: false, baseline: 2, scenario: 1, delta: -1, delta_pct: -50, direction: "better", significant: true, ...over,
  });

  it("colours significant changes only", () => {
    expect(kpiDelta(row({}))).toEqual({ text: "−50 %", tone: "ok", title: "Clearly better than the baseline" });
    expect(kpiDelta(row({ direction: "worse", delta_pct: 12.4 }))).toMatchObject({ text: "+12 %", tone: "err" });
    expect(kpiDelta(row({ significant: false, delta_pct: -4.26 }))).toMatchObject({ text: "−4.3 %", tone: "default", title: "Within the random variation between runs" });
    expect(kpiDelta(row({ direction: "same", delta_pct: 0.2 }))).toMatchObject({ text: "same" });
    expect(kpiDelta(row({ direction: "n/a" }))).toBeNull();
    expect(kpiDelta(null)).toBeNull();
    expect(kpiDelta(row({ delta_pct: null, delta: 3, direction: "changed" }))).toMatchObject({ text: "+3.0", tone: "default" });
  });
});

describe("insight", () => {
  it("leads with the simulator's warnings", () => {
    const w = "Seats are the bottleneck: about 8 people (median) found no free table.";
    expect(insight({ warnings: [w], kpis: CAFE })).toEqual({ tone: "warn", title: "One thing stands out", lines: [w] });
  });

  it("explains a calm result with its numbers", () => {
    expect(insight({ warnings: [], kpis: CAFE })).toEqual({
      tone: "ok", title: "No bottleneck flagged",
      lines: ["Busiest staff: cashier at 45 % of their time.", "6.9 % of people left without being served."],
    });
    expect(insight({ kpis: {} }).lines).toEqual(["The simulator flagged no bottleneck for this scenario."]);
  });
});

describe("crowding and clock helpers", () => {
  it("describes Fruin levels of service", () => {
    expect(losInfo("A")).toEqual({ label: "Free flow", tone: "ok" });
    expect(losInfo("D").tone).toBe("warn");
    expect(losInfo("F")).toEqual({ label: "Jammed", tone: "err" });
  });

  it("adds minutes to a clock time", () => {
    expect(clockAdd("07:00", 180)).toBe("10:00");
    expect(clockAdd("23:30", 45)).toBe("00:15");
    expect(clockAdd(undefined, 90)).toBe("01:30");
    expect(clockMinutes("08:15")).toBe(495);
    expect(clockMinutes("nope")).toBeNull();
  });
});

describe("chart axes", () => {
  it("picks nice y steps", () => {
    expect(niceScale(36, 4)).toMatchObject({ max: 40, step: 10, ticks: [0, 10, 20, 30, 40], digits: 0 });
    expect(niceScale(5.8, 4)).toMatchObject({ max: 6, step: 2, ticks: [0, 2, 4, 6] });
    expect(niceScale(0.2012, 4)).toMatchObject({ max: 0.3, step: 0.1, ticks: [0, 0.1, 0.2, 0.3], digits: 1 });
    expect(niceScale(0.2012, 6)).toMatchObject({ step: 0.05, ticks: [0, 0.05, 0.1, 0.15, 0.2, 0.25], digits: 2 });
    expect(niceScale(11, 4)).toMatchObject({ step: 5, max: 15 });
    expect(niceScale(0)).toEqual({ max: 1, step: 1, ticks: [0, 1], digits: 0 });
    expect(niceScale(Number.NaN).max).toBe(1);
    expect(stepDigits(0.25)).toBe(2);
    expect(stepDigits(2.5)).toBe(1);
    expect(stepDigits(50)).toBe(0);
  });

  it("puts x ticks on round clock times that fit the width", () => {
    const clock = Array.from({ length: 180 }, (_, i) => clockAdd("07:00", i));
    const wide = timeTicks(clock, 560);
    expect(wide.map((t) => t.label)).toEqual(["07:00", "07:30", "08:00", "08:30", "09:00", "09:30"]);
    const narrow = timeTicks(clock, 300);
    expect(narrow.map((t) => t.label)).toEqual(["07:00", "08:00", "09:00"]);
    expect(timeTicks(clockAdd("18:20", 0).split(" "), 400)).toEqual([{ index: 0, label: "18:20" }]);
    expect(timeTicks([], 400)).toEqual([]);
    const odd = Array.from({ length: 50 }, (_, i) => clockAdd("18:07", i));
    expect(timeTicks(odd, 600).map((t) => t.label)).toEqual(["18:10", "18:20", "18:30", "18:40", "18:50"]);
  });

  it("finds peaks and hovered points", () => {
    expect(peakIndex([1, 5, 3, 5])).toBe(1);
    expect(peakIndex([Number.NaN, 2])).toBe(1);
    expect(peakIndex([])).toBe(-1);
    expect(indexAt(50, 50, 450, 181)).toBe(0);
    expect(indexAt(250, 50, 450, 181)).toBe(90);
    expect(indexAt(999, 50, 450, 181)).toBe(180);
    expect(indexAt(10, 50, 450, 1)).toBe(0);
  });
});

describe("scenario form helpers", () => {
  it("describes distributions in plain words", () => {
    expect(describeDist({ kind: "uniform", low: 45, high: 90, unit: "s" })).toBe("45–90 s");
    expect(describeDist({ kind: "lognormal", mean: 35, sd: 15, unit: "min", cap: 180 })).toBe("about 35 min (± 15), at most 180 min");
    expect(describeDist({ kind: "triangular", low: 5, mode: 10, high: 15, unit: "min" })).toBe("5–15 min, most often 10");
    expect(describeDist({ kind: "fixed", value: 4, unit: "count" })).toBe("always 4");
    expect(describeDist({ kind: "exponential", mean: 2.5, unit: "min" })).toBe("about 2.5 min on average");
  });

  it("switches kinds around the same average", () => {
    expect(switchDistKind({ kind: "uniform", low: 45, high: 90, unit: "s", cap: null }, "normal"))
      .toEqual({ kind: "normal", unit: "s", cap: null, value: null, mean: 67.5, sd: 20.25, low: null, mode: null, high: null });
    expect(switchDistKind({ kind: "lognormal", mean: 10, sd: 3, unit: "min", cap: 60 }, "uniform"))
      .toMatchObject({ kind: "uniform", low: 7, high: 13, mean: null, cap: 60 });
  });

  it("names service steps", () => {
    expect(serviceLabel("table_order")).toBe("Order taken at the table");
    expect(serviceLabel("new_step_x")).toBe("New step x");
  });
});

describe("results layout helpers", () => {
  it("balances groups into the shortest column, in order", async () => {
    const { balanceColumns } = await import("./chartMath");
    expect(balanceColumns([100, 300, 100, 100, 50], 3)).toEqual([[0, 3], [1], [2, 4]]);
    expect(balanceColumns([100, 100], 4)).toEqual([[0], [1]]);
    expect(balanceColumns([10, 20, 30], 0)).toEqual([[0, 1, 2]]);
    expect(balanceColumns([], 3)).toEqual([[]]);
  });

  it("keeps technical run notes out of the insight", async () => {
    const { splitWarnings, insight: ins } = await import("./kpis");
    const w = ["Parallel workers were unavailable (BrokenProcessPool); seeds ran one after another.", "Seats are the bottleneck: about 6 people found no free table."];
    expect(splitWarnings(w)).toEqual({ findings: [w[1]], notes: [w[0]] });
    expect(ins({ warnings: w, kpis: {} }).lines).toEqual([w[1]]);
    expect(ins({ warnings: [w[0]], kpis: {} }).tone).toBe("ok");
    expect(splitWarnings(null)).toEqual({ findings: [], notes: [] });
  });
});
