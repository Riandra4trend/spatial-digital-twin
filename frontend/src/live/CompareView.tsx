import { ArrowDownRight, ArrowUpRight, GitCompareArrows, Minus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { HeatGrid, Layout } from "../api/types";
import { ErrorBox, Section, VizCard } from "../components/ui";
import { fmtNum } from "../lib/format";
import { useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { isoLocal } from "./data";
import { PeriodPicker, validPeriod, type Period } from "./PeriodPicker";

interface Delta { a: number | null; b: number | null; diff: number | null; pct: number | null }
interface CompareData { a: { heatmap: HeatGrid }; b: { heatmap: HeatGrid }; delta: Record<string, Delta> }

const ROWS: [string, string, (v: number) => string][] = [
  ["visitors", "Visitors", (v) => fmtNum(v, 0)],
  ["arrivals_per_hour", "Arrivals per hour", (v) => fmtNum(v)],
  ["avg_dwell_min", "Average stay (min)", (v) => fmtNum(v)],
  ["peak_occupancy", "Peak occupancy", (v) => fmtNum(v, 0)],
  ["avg_queue_length", "Average queue", (v) => fmtNum(v)],
  ["avg_wait_min", "Average wait (min)", (v) => fmtNum(v)],
];

const day = 86400_000;
const defaults = (): [Period, Period] => {
  const now = Date.now();
  return [[isoLocal(new Date(now - 8 * day)), isoLocal(new Date(now - 7 * day))], [isoLocal(new Date(now - day)), isoLocal(new Date(now))]];
};

/** Two periods side by side: heat on the plan and the headline numbers with their change. */
export function CompareView({ spaceId, layout }: { spaceId: string; layout: Layout }) {
  const lib = useLibraryIndex();
  const [periods, setPeriods] = useState<[Period, Period]>(defaults);
  const [res, setRes] = useState<CompareData | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const run = useCallback(async ([a, b]: [Period, Period]) => {
    if (!validPeriod(a) || !validPeriod(b)) {
      setError(new Error("Each period must end after it starts."));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      setRes(await api.get<CompareData>(`/spaces/${spaceId}/periods/compare`, {
        a_start: new Date(a[0]).toISOString(), a_end: new Date(a[1]).toISOString(),
        b_start: new Date(b[0]).toISOString(), b_end: new Date(b[1]).toISOString(),
      }));
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }, [spaceId]);

  useEffect(() => {
    run(defaults());
  }, [run]);

  const quiet = !!res && !Object.values(res.delta).some((d) => (d?.a ?? 0) > 0 || (d?.b ?? 0) > 0);
  return (
    <div className="stack">
      <div className="card live-controls compare-controls">
        <PeriodPicker label="Period A" value={periods[0]} onChange={(p) => setPeriods([p, periods[1]])} presets={false} />
        <PeriodPicker label="Period B" value={periods[1]} onChange={(p) => setPeriods([periods[0], p])} presets={false} />
        <button type="button" className="btn primary" disabled={busy} onClick={() => run(periods)}>
          {busy ? <span className="spin" /> : <GitCompareArrows />}Compare
        </button>
      </div>
      <ErrorBox error={error} retry={() => run(periods)} />
      {res && (
        <>
          <div className="compare-heat">
            {(["a", "b"] as const).map((k) => (
              <VizCard key={k} className="compare-plan" hud={{ tl: <span className={`badge ${k === "a" ? "" : "info"}`}>Period {k.toUpperCase()}</span> }}>
                <PlanCanvas layout={layout} library={lib.data} heat={res[k].heatmap.cols ? res[k].heatmap : null} showLabels={false} />
              </VizCard>
            ))}
          </div>
          <Section solid title="What changed" subtitle={quiet ? "No movement was recorded in either period yet — numbers appear once cameras have watched for a while." : undefined}>
            <div className="scroll-x">
              <table className="t compare-table">
                <thead><tr><th>Metric</th><th className="num">A</th><th className="num">B</th><th className="num">Change</th></tr></thead>
                <tbody>
                  {ROWS.map(([key, label, f]) => {
                    const d = res.delta[key];
                    const pct = d?.pct;
                    const Icon = pct === null || pct === undefined || Math.abs(pct) < 0.5 ? Minus : pct > 0 ? ArrowUpRight : ArrowDownRight;
                    return (
                      <tr key={key}>
                        <td>{label}</td>
                        <td className="num">{d?.a !== null && d?.a !== undefined ? f(d.a) : "–"}</td>
                        <td className="num">{d?.b !== null && d?.b !== undefined ? f(d.b) : "–"}</td>
                        <td className="num">
                          {pct !== null && pct !== undefined ? (
                            <span className={`delta ${pct > 0.5 ? "up" : pct < -0.5 ? "down" : ""}`}>
                              <Icon />{`${pct > 0 ? "+" : ""}${pct.toFixed(0)}%`}
                            </span>
                          ) : d?.a === 0 && (d.b ?? 0) > 0 ? (
                            <span className="delta up" title="Nothing was recorded in period A"><ArrowUpRight />new</span>
                          ) : <span className="muted">–</span>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Section>
        </>
      )}
    </div>
  );
}
