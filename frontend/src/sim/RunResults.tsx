import {
  Armchair, CircleCheck, CircleX, Clock, DoorOpen, Footprints, Gauge, Hourglass, Lightbulb, ListOrdered, Map as MapIcon, Ruler,
  Timer, TrendingUp, Users, UserX, type LucideIcon,
} from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";

import { api } from "../api/client";
import type { Layout, Option, SimulationRun } from "../api/types";
import { Chip, EmptyState, Field, Section, Skeleton, StatTile, VizCard, type Tone } from "../components/ui";
import { fmtAgo, fmtDuration, plural } from "../lib/format";
import { useAsync, useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { toScreen } from "../plan/planMath";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { heatColor } from "../theme/vizPalette";
import {
  clockAdd, fmtKpi, fmtRange, groupKpis, insight, kpiDelta, losInfo, pickHeadline, splitWarnings, unitText, type KpiGroupId, type SimResults,
} from "./kpis";
import { SeriesChart, type ChartTone } from "./SeriesChart";
import { balanceColumns } from "./chartMath";
import { useWidth } from "./useWidth";

const KPI_ICON: [RegExp, LucideIcon][] = [
  [/^(throughput|transactions|lines_per|orders_completed|served)/, TrendingUp],
  [/^(lost_|unseated)/, UserX],
  [/queue/, ListOrdered],
  [/seated/, Armchair],
  [/cycle_time/, Timer],
  [/wait/, Hourglass],
  [/^walk_/, Footprints],
  [/occupancy/, Users],
  [/dwell/, Clock],
];
const kpiIcon = (key: string): LucideIcon => KPI_ICON.find(([re]) => re.test(key))?.[1] ?? Gauge;

const GROUP_ICON: Record<KpiGroupId, LucideIcon> = {
  flow: TrendingUp, waiting: Hourglass, lost: UserX, occupancy: Users, visit: Clock, staff: Gauge, walking: Footprints, crowding: MapIcon, other: Ruler,
};

function DeltaChip({ row, compact }: { row: Parameters<typeof kpiDelta>[0]; compact?: boolean }) {
  const d = kpiDelta(row);
  if (!d || (compact && d.text === "same")) return null;
  return <span className={`sim-delta ${d.tone}${compact ? " compact" : ""}`} title={d.title}>{d.text}{!compact && d.tone === "default" && d.text !== "same" ? " · within noise" : ""}</span>;
}

// ------------------------------------------------------------------------------------------------ headline + insight

function Headline({ res }: { res: SimResults }) {
  const keys = pickHeadline(res.template, res.kpis);
  const lostPct = res.kpis.lost_pct?.median ?? null;
  return (
    <div className="sim-headline">
      {keys.map((key, i) => {
        const k = res.kpis[key];
        const unit = k.unit ?? "";
        const row = res.comparison?.kpis?.[key];
        const d = kpiDelta(row);
        const Icon = kpiIcon(key);
        let tone: Tone = i === 0 ? "sunset" : i === 1 ? "holo" : "default";
        if (d && d.tone !== "default") tone = d.tone;
        else if ((key === "lost_total" || key === "lost_pct") && lostPct !== null && lostPct >= 10) tone = "warn";
        return (
          <StatTile key={key} label={k.label ?? key} icon={<Icon />} tone={tone}
            value={fmtKpi(k.median, unit)} unit={unit || undefined}
            hint={<span className="stat-range"><span className="mono">likely {fmtRange(k, unit)}</span>{row && <DeltaChip row={row} />}</span>} />
        );
      })}
    </div>
  );
}

function InsightCallout({ res, summary }: { res: SimResults; summary: string | null }) {
  const ins = insight(res);
  const cmp = res.comparison;
  return (
    <div className={`sim-insight ${ins.tone}`}>
      <span className="insight-icon" aria-hidden="true">{ins.tone === "warn" ? <Lightbulb /> : <CircleCheck />}</span>
      <div className="insight-body">
        <b>{ins.title}</b>
        <ul>{ins.lines.map((l) => <li key={l}>{l}</li>)}</ul>
        {cmp && (cmp.headline?.length ?? 0) > 0 && (
          <div className="insight-compare">
            <span className="small muted">Compared with {cmp.baseline?.name ? `“${cmp.baseline.name}”` : "the baseline"}</span>
            <ul>{cmp.headline!.map((l) => <li key={l}>{l}</li>)}</ul>
            {(cmp.notes ?? []).map((n) => <p key={n} className="small muted">{n}</p>)}
          </div>
        )}
        {summary && (
          <details className="insight-summary">
            <summary>Read the summary</summary>
            <p>{summary}</p>
          </details>
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ remaining KPIs

const GROUP_MIN_PX = 280;
const GROUP_GAP_PX = 14;

function KpiGroups({ res }: { res: SimResults }) {
  const [ref, width] = useWidth<HTMLDivElement>(1200);
  const head = pickHeadline(res.template, res.kpis);
  const groups = groupKpis(res.kpis, head);
  if (!groups.length) return <div ref={ref} />;
  // Balanced masonry: estimated heights (title + rows; rows with a long label or a delta chip are taller).
  const cmp = res.comparison?.kpis ?? {};
  const heights = groups.map((g) => 46 + g.keys.reduce((h, k) => h + ((res.kpis[k].label ?? k).length > 24 || cmp[k] ? 52 : 37), 0));
  const columns = balanceColumns(heights, Math.floor((width + GROUP_GAP_PX) / (GROUP_MIN_PX + GROUP_GAP_PX)));
  return (
    <div ref={ref} className="kpi-groups" style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` }}>
      {columns.map((col, c) => (
        <div key={c} className="kpi-col">
          {col.map((gi) => <KpiGroupCard key={groups[gi].id} group={groups[gi]} res={res} />)}
        </div>
      ))}
    </div>
  );
}

function KpiGroupCard({ group: g, res }: { group: ReturnType<typeof groupKpis>[number]; res: SimResults }) {
  const Icon = GROUP_ICON[g.id];
  return (
    <div className="kpi-group">
      <h3><Icon aria-hidden="true" />{g.title}</h3>
      <dl>
        {g.keys.map((key) => {
          const k = res.kpis[key];
          const unit = k.unit ?? "";
          const row = res.comparison?.kpis?.[key];
          return (
            <div key={key} className="kpi-row" title={k.description || undefined}>
              <dt>{k.label ?? key}</dt>
              <dd>
                <span className="kpi-val"><b className="mono">{fmtKpi(k.median, unit)}</b>{unit && <small>{unitText(unit).trim()}</small>}</span>
                <span className="kpi-rng mono">{fmtRange(k, unit)}</span>
                {row && <DeltaChip row={row} compact />}
              </dd>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ charts

const seriesTone = (name: string, i: number): ChartTone =>
  /queue|wait/.test(name) ? "sunset" : /seat/.test(name) ? "mint" : /occup|inside/.test(name) ? "holo" : (["holo", "sunset", "mint"] as const)[i % 3];

function Charts({ res, runs }: { res: SimResults; runs: number }) {
  const series = Object.entries(res.timeseries ?? {}).filter(([, s]) => s && s.median?.length);
  if (!series.length) return null;
  return (
    <Section title="Over the day"
      subtitle={<>The line is the median of {plural(runs, "run")}; the shaded band is the likely range (p10–p90). Hover, tap or use the arrow keys to read a minute.</>}>
      <div className="sim-charts">
        {series.map(([name, s], i) => (
          <figure key={name} className="chart-card">
            <figcaption><b>{s.label}</b><span>{s.unit}</span></figcaption>
            <SeriesChart band={s} tone={seriesTone(name, i)} />
          </figure>
        ))}
      </div>
    </Section>
  );
}

// ------------------------------------------------------------------------------------------------ crowding

function HeatLegend({ max, unit }: { max: number; unit: string }) {
  const stops = [0.08, 0.25, 0.5, 0.75, 1].map((t) => `${heatColor(t)} ${Math.round(t * 100)}%`).join(", ");
  return (
    <div className="sim-heat-legend">
      <div className="heat-bar" style={{ background: `linear-gradient(90deg, ${stops})` }} />
      <div className="heat-scale mono"><span>0</span><span>{fmtKpi(max / 2, unit)}</span><span>{fmtKpi(max, unit)} {unit}</span></div>
    </div>
  );
}

function Crowding({ res, optionId }: { res: SimResults; optionId: string }) {
  const layout = useAsync(() => api.get<Option & { layout: Layout }>(`/options/${optionId}`).then((o) => o.layout), [optionId]);
  const lib = useLibraryIndex();
  const [active, setActive] = useState<number | null>(null);
  const spots = (res.hotspots ?? []).slice(0, 6);
  const heat = res.heatmap ?? null;
  const evac = res.evacuation;
  if (!heat && !spots.length && !evac) return null;
  const unit = heat?.unit ?? "p/m²";
  return (
    <Section title="Where it gets crowded" subtitle="The busiest minute at every spot, rated with Fruin's level of service (A free flow … F jammed).">
      <div className="crowd-layout">
        <VizCard className="heat-viz" hud={{ tl: <Chip icon={<MapIcon />}>Peak crowding</Chip> }}>
          {layout.data ? (
            <PlanCanvas layout={layout.data} library={lib.data} heat={heat} showLabels={false}
              overlay={(view) => (
                <g className="hotspot-pins">
                  {spots.map((h, i) => {
                    const [sx, sy] = toScreen(view, [h.x, h.y]);
                    return (
                      <g key={i} className={`pin ${losInfo(h.los).tone}${active === i ? " active" : ""}`} transform={`translate(${sx.toFixed(1)} ${sy.toFixed(1)})`}>
                        <circle r={active === i ? 14 : 11} />
                        <text y={4} textAnchor="middle">{i + 1}</text>
                      </g>
                    );
                  })}
                </g>
              )} />
          ) : layout.error ? (
            <EmptyState art="twin" title="The plan could not be loaded">{String(layout.error.message)}</EmptyState>
          ) : <Skeleton height="100%" radius={0} />}
        </VizCard>
        <div className="crowd-side">
          {heat && <HeatLegend max={heat.max ?? Math.max(0, ...heat.values)} unit={unit} />}
          {spots.length ? (
            <ol className="hotspots">
              {spots.map((h, i) => {
                const los = losInfo(h.los);
                return (
                  <li key={i} className={`hotspot ${los.tone}${active === i ? " active" : ""}`} tabIndex={0}
                    onMouseEnter={() => setActive(i)} onMouseLeave={() => setActive(null)} onFocus={() => setActive(i)} onBlur={() => setActive(null)}>
                    <span className="hs-num" aria-hidden="true">{i + 1}</span>
                    <div className="hs-text">
                      <b>{h.near || `At ${h.x.toFixed(1)}, ${h.y.toFixed(1)} m`}</b>
                      <span>{h.kind === "standing" ? "Standing crowd" : "Walking crowd"}{h.clock ? ` · worst at ${h.clock}` : ""}{h.congested_minutes ? ` · crowded ${Math.round(h.congested_minutes)} min` : ""}</span>
                    </div>
                    <div className="hs-right">
                      <span className={`badge ${los.tone}`} title={`Fruin level of service ${h.los}`}>{h.los} · {los.label}</span>
                      <span className="mono small">{fmtKpi(h.peak_density, "p/m²")} p/m²</span>
                    </div>
                  </li>
                );
              })}
            </ol>
          ) : <div className="ok-box small">No crowded spots: density stays comfortable everywhere.</div>}
          {evac && evac.evacuation_s !== null && (
            <div className="evac-card">
              <span className="evac-icon" aria-hidden="true"><DoorOpen /></span>
              <div>
                <b>Evacuation check</b>
                <span>{plural(Math.round(evac.occupants), "person", "people")} out in about {fmtDuration(evac.evacuation_s)}{evac.exits?.length ? ` through ${plural(evac.exits.length, "exit")}` : ""}.</span>
                {evac.model && <span className="small muted">{evac.model}</span>}
                {(evac.warnings ?? []).map((w) => <span key={w} className="small text-warn">{w}</span>)}
              </div>
            </div>
          )}
        </div>
      </div>
    </Section>
  );
}

// ------------------------------------------------------------------------------------------------ calibration

interface CalibrationReport {
  status?: string; passed?: boolean; summary?: string; tolerance_pct?: number; suggestions?: string[];
  metrics?: { metric: string; label: string; unit: string; observed: number; simulated: number | null; error_pct: number | null; within_tolerance: boolean; target?: boolean }[];
}

const OBSERVED: [string, string, string][] = [
  ["avg_queue_length", "Average queue", "people"],
  ["avg_wait_min", "Average wait", "min"],
  ["avg_dwell_min", "Average visit", "min"],
  ["throughput_per_h", "Throughput", "per hour"],
  ["peak_occupancy", "Peak occupancy", "people"],
];

function Calibration({ run }: { run: SimulationRun }) {
  const canRun = useAuth((s) => s.can("sim:run"));
  const [observed, setObserved] = useState<Record<string, string>>({});
  const [report, setReport] = useState<CalibrationReport | null>(run.calibration as CalibrationReport | null);
  const [busy, setBusy] = useState(false);
  const values = Object.entries(observed).filter(([, v]) => v.trim() !== "" && Number.isFinite(Number(v)));
  const check = async () => {
    setBusy(true);
    try {
      setReport(await api.post<CalibrationReport>(`/runs/${run.id}/calibrate`, { observed: Object.fromEntries(values.map(([k, v]) => [k, Number(v)])) }));
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  if (!canRun && !report) return null;
  return (
    <Section title="Check against reality"
      subtitle="Measured the real place over a similar period? Enter what you saw — queue, wait and visit length are the targets (within ±15 %).">
      {canRun && (
        <form className="calib-form" onSubmit={(e) => { e.preventDefault(); if (values.length) void check(); }}>
          {OBSERVED.map(([k, label, unit]) => (
            <Field key={k} label={label}>
              <span className="input-suffix">
                <input type="number" inputMode="decimal" min={0} step="any" value={observed[k] ?? ""} placeholder="–"
                  onChange={(e) => setObserved({ ...observed, [k]: e.target.value })} />
                <span>{unit}</span>
              </span>
            </Field>
          ))}
          <div className="calib-action"><button type="submit" className="btn" disabled={!values.length || busy}>{busy ? <span className="spin" /> : <Ruler />}Compare</button></div>
        </form>
      )}
      {report && (
        <div className="calib-result">
          <div className={report.passed ? "ok-box" : "warn-box"}>
            <b>{report.passed ? "Matches what you measured" : report.status === "insufficient_data" ? "Add a queue, wait or visit time" : "Not a match yet"}</b>
            {report.summary && <span> — {report.summary}</span>}
          </div>
          {(report.metrics ?? []).length > 0 && (
            <div className="scroll-x">
              <table className="t calib-table">
                <thead><tr><th>Metric</th><th className="num">Simulated</th><th className="num">Measured</th><th className="num">Off by</th><th /></tr></thead>
                <tbody>
                  {report.metrics!.map((m) => (
                    <tr key={m.metric}>
                      <td>{m.label}{m.target ? "" : <span className="small muted"> (info)</span>}</td>
                      <td className="num mono">{fmtKpi(m.simulated, m.unit)}</td>
                      <td className="num mono">{fmtKpi(m.observed, m.unit)}</td>
                      <td className="num mono">{m.error_pct === null ? "–" : `${m.error_pct > 0 ? "+" : ""}${m.error_pct.toFixed(0)} %`}</td>
                      <td>{m.within_tolerance ? <CircleCheck className="text-ok" aria-label="within tolerance" /> : <CircleX className="text-err" aria-label="outside tolerance" />}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {(report.suggestions ?? []).length > 0 && (
            <ul className="calib-tips">{report.suggestions!.map((s) => <li key={s}>{s}</li>)}</ul>
          )}
        </div>
      )}
    </Section>
  );
}

// ------------------------------------------------------------------------------------------------ results

/** Everything a finished run shows, results first (SPEC_DESIGN §10). `meta` is extra content for the header row. */
export function RunResults({ run, meta }: { run: SimulationRun; meta?: ReactNode }) {
  const res = run.results as SimResults | null;
  const runs = res?.seeds?.length ?? run.seeds;
  const span = useMemo(() => {
    if (!res?.start_time || !res.duration_min) return null;
    return `${res.start_time}–${clockAdd(res.start_time, res.duration_min)}`;
  }, [res?.start_time, res?.duration_min]);
  if (!res || !res.kpis) return null;
  const notes = splitWarnings(res.warnings).notes;
  return (
    <div className="sim-results">
      <div className="results-head">
        <h2>Results</h2>
        <div className="results-meta">
          <Chip>{plural(runs, "run")}</Chip>
          {span && <Chip icon={<Clock />}>{span}</Chip>}
          {run.completed_at && <span className="small muted">finished {fmtAgo(run.completed_at)}</span>}
          {meta}
        </div>
      </div>
      <Headline res={res} />
      <InsightCallout res={res} summary={run.summary} />
      <KpiGroups res={res} />
      <Charts res={res} runs={runs} />
      <Crowding res={res} optionId={run.option_id} />
      {((res.assumptions ?? []).length > 0 || notes.length > 0) && (
        <details className="sim-assumptions card">
          <summary>How the model works — its assumptions</summary>
          <ul>{(res.assumptions ?? []).map((a) => <li key={a}>{a}</li>)}</ul>
          {notes.length > 0 && <>
            <p className="small muted notes-title">Notes about this run</p>
            <ul>{notes.map((n) => <li key={n}>{n}</li>)}</ul>
          </>}
        </details>
      )}
      <Calibration key={run.id} run={run} />
    </div>
  );
}
