import { Flame, Route } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { HeatGrid, Layout, Vec2 } from "../api/types";
import { ErrorBox, Section, Skeleton, VizCard } from "../components/ui";
import { fmtPct, plural } from "../lib/format";
import { useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { toScreen } from "../plan/planMath";
import { lastPeriod, PeriodPicker, periodQuery, validPeriod, type Period } from "./PeriodPicker";

interface RoutesData {
  tracks: number;
  routes: { route: string[]; tracks: number; share: number; median_duration_s: number | null }[];
  flows: { from: Vec2; to: Vec2; count: number }[];
}

/** Where people spent time (heat) and how they moved (busiest flows and most-used routes) over a period. */
export function HeatView({ spaceId, layout }: { spaceId: string; layout: Layout }) {
  const lib = useLibraryIndex();
  const [period, setPeriod] = useState<Period>(() => lastPeriod(8 * 3600_000));
  const [heat, setHeat] = useState<(HeatGrid & { samples?: number }) | null>(null);
  const [routes, setRoutes] = useState<RoutesData | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(async (p: Period) => {
    if (!validPeriod(p)) {
      setError(new Error("The end of the period must be after its start."));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const q = periodQuery(p);
      const [h, r] = await Promise.all([
        api.get<HeatGrid & { samples: number }>(`/spaces/${spaceId}/heatmap`, { ...q, cell: 0.5 }),
        api.get<RoutesData>(`/spaces/${spaceId}/routes`, q),
      ]);
      setHeat(h.cols ? h : null);
      setRoutes(r);
      setLoaded(true);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }, [spaceId]);

  useEffect(() => {
    load(lastPeriod(8 * 3600_000));
  }, [load]);

  const flows = routes?.flows || [];
  const maxFlow = Math.max(1, ...flows.map((f) => f.count));
  const noData = loaded && !heat?.samples && !(routes?.tracks);
  return (
    <div className="stack">
      <div className="card live-controls">
        <PeriodPicker value={period} onChange={setPeriod} onPreset={load} />
        <button type="button" className="btn primary" disabled={busy} onClick={() => load(period)}>
          {busy ? <span className="spin" /> : <Flame />}Show heat
        </button>
      </div>
      <ErrorBox error={error} retry={() => load(period)} />
      <div className="split-main live-split">
        <VizCard className="live-plan" hud={{
          tl: heat ? <span className="badge"><Flame />Time spent per spot</span> : undefined,
          bl: heat ? (
            <div className="heat-legend" aria-label="Heat scale: from little to a lot of time spent">
              <span className="small">less</span><span className="heat-ramp" /><span className="small">more</span>
            </div>
          ) : undefined,
        }}>
          <PlanCanvas layout={layout} library={lib.data} heat={heat} showLabels={false} overlay={(v) => (
            <g style={{ pointerEvents: "none" }}>
              {flows.slice(0, 250).map((f, i) => {
                const a = toScreen(v, f.from), b = toScreen(v, f.to);
                const k = f.count / maxFlow;
                return <line key={i} x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke="var(--viz-flow)" strokeOpacity={0.25 + 0.6 * k} strokeWidth={1 + 5 * k} strokeLinecap="round" />;
              })}
            </g>
          )} />
          {noData && <div className="viz-note"><Flame />No movement recorded in this period yet.</div>}
        </VizCard>
        <Section title="Most-used routes" subtitle={routes ? `${plural(routes.tracks, "track")} · purple lines show the busiest flows` : undefined}>
          {!loaded ? (
            <div className="stack"><Skeleton height={18} /><Skeleton height={18} width="80%" /><Skeleton height={18} width="60%" /></div>
          ) : !routes || routes.routes.length === 0 ? (
            <p className="muted small"><Route className="inline-icon" />No routes between zones in this period.</p>
          ) : (
            <ol className="route-list">
              {routes.routes.slice(0, 12).map((r, i) => (
                <li key={i}>
                  <div className="route-name">{r.route.join(" → ")}</div>
                  <div className="route-bar"><span style={{ width: `${Math.max(3, r.share * 100)}%` }} /></div>
                  <div className="route-meta small muted">
                    <span className="mono">{fmtPct(r.share)}</span>
                    {r.median_duration_s ? <span>· median {Math.max(1, Math.round(r.median_duration_s / 60))} min</span> : null}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </Section>
      </div>
    </div>
  );
}
