import {
  Armchair,
  ArrowLeftRight,
  CircleAlert,
  Columns2,
  DoorOpen,
  Eye,
  FileDown,
  GitCompareArrows,
  Layers2,
  LandPlot,
  Route,
  TriangleAlert,
  Trophy,
  Users,
} from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { api, download } from "../api/client";
import type { Diff, Layout, Metrics, Option, Space, Twin, Violation } from "../api/types";
import { EmptyState, ErrorBox, Loading, PageHeader, Section, Segmented, Tabs, VizCard } from "../components/ui";
import { compareRow, fmtDelta, type Better } from "../editor/editorModel";
import { fmtArea, fmtNum, fmtPct } from "../lib/format";
import { useAsync, useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { DIFF_COLORS } from "../theme/vizPalette";
import { Viewer3D, type CameraState, type ViewerHandle } from "../viewer/Viewer3D";
import "../editor/compare.css";

interface CompareRow { option: Option; metrics: Metrics; violations: Violation[]; diff_vs_first: Diff | null }
type Mode = "side" | "swipe" | "overlay";

const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

function diffColors(diff: Diff | null): Map<string, string> {
  const m = new Map<string, string>();
  if (!diff) return m;
  diff.objects.added.forEach((id) => m.set(id, DIFF_COLORS.added));
  diff.objects.moved.forEach((x) => m.set(x.id, DIFF_COLORS.moved));
  diff.objects.rotated.forEach((x) => m.set(x.id, DIFF_COLORS.moved));
  diff.objects.resized.forEach((x) => m.set(x.id, DIFF_COLORS.resized));
  return m;
}

const LEGEND: { key: keyof typeof DIFF_COLORS; label: string }[] = [
  { key: "added", label: "Added" },
  { key: "removed", label: "Removed" },
  { key: "moved", label: "Moved or turned" },
  { key: "resized", label: "Resized" },
];

/** HUD chips: what changed against the reference option, by kind (only kinds that occur). */
function DiffChips({ diff }: { diff: Diff | null }) {
  if (!diff) return <span className="chip">Reference</span>;
  const s = diff.summary;
  const parts = [
    { n: s.added, label: "added", c: DIFF_COLORS.added },
    { n: s.removed, label: "removed", c: DIFF_COLORS.removed },
    { n: s.moved + s.rotated, label: "moved", c: DIFF_COLORS.moved },
    { n: s.resized, label: "resized", c: DIFF_COLORS.resized },
  ].filter((p) => p.n > 0);
  if (!parts.length) return <span className="chip">No furniture changes</span>;
  return (
    <>
      {parts.map((p) => (
        <span key={p.label} className="chip cmp-diffchip" style={{ ["--c" as string]: p.c }}>{p.n} {p.label}</span>
      ))}
    </>
  );
}

interface Kpi {
  label: string;
  icon: ReactNode;
  get: (m: Metrics) => number | null;
  fmt: (v: number | null) => string;
  better: Better;
  /** Delta formatting: decimals, unit and a scale (shares are shown in percentage points). */
  digits: number;
  unit: string;
  scale?: number;
}

export default function ComparePage() {
  const { twinId } = useParams();
  const [params] = useSearchParams();
  const can = useAuth((s) => s.can);
  const ids = (params.get("ids") || "").split(",").filter(Boolean).slice(0, 4);
  const enough = ids.length >= 2;
  const data = useAsync(async () => {
    if (!enough) return null;
    const r = await api.post<{ options: CompareRow[] }>("/options/compare", { option_ids: ids });
    const layouts = await Promise.all(ids.map((id) => api.get<Option & { layout: Layout }>(`/options/${id}`)));
    return { rows: r.options, layouts: layouts.map((o) => o.layout) };
  }, [ids.join(",")]);
  const twin = useAsync(async () => (twinId ? api.get<Twin>(`/twins/${twinId}`) : null), [twinId]);
  const spaceId = data.data?.rows[0]?.option.space_id ?? twin.data?.space_id;
  const space = useAsync(async () => (spaceId ? api.get<Space>(`/spaces/${spaceId}`) : null), [spaceId]);
  const lib = useLibraryIndex();
  const [mode, setMode] = useState<Mode>("side");
  const [dim, setDim] = useState<"3d" | "2d">("3d");
  const [cam, setCam] = useState<CameraState | null>(null);
  const [swipe, setSwipe] = useState(0.5);
  const [other, setOther] = useState(1);
  const viewers = useRef<(ViewerHandle | null)[]>([]);
  const [reporting, setReporting] = useState(false);

  const removedGhosts = useMemo(() => {
    if (!data.data) return [];
    const first = data.data.layouts[0];
    return data.data.rows.map((r) => {
      if (!r.diff_vs_first) return null;
      const removed = new Set(r.diff_vs_first.objects.removed);
      const colors = new Map([...removed].map((id) => [id, DIFF_COLORS.removed] as [string, string]));
      return { layout: { ...first, objects: first.objects.filter((o) => removed.has(o.id)) }, colors };
    });
  }, [data.data]);

  const crumbs = [{ label: "Spaces", to: "/" }, { label: space.data?.name ?? "Space", to: spaceId ? `/spaces/${spaceId}` : undefined }, { label: "Compare" }];

  if (!enough) {
    return (
      <div className="page">
        <PageHeader title="Compare options" icon={<GitCompareArrows />} crumbs={crumbs} />
        <div className="card">
          <EmptyState art="chart" title="Pick two to four options"
            actions={spaceId ? <Link className="btn primary" to={`/spaces/${spaceId}`}>Choose options</Link> : <Link className="btn" to="/">Go to spaces</Link>}>
            Tick 2–4 options on the space page and press Compare to see them side by side, with the differences highlighted.
          </EmptyState>
        </div>
      </div>
    );
  }
  if (data.error) return <div className="page"><PageHeader title="Compare options" icon={<GitCompareArrows />} crumbs={crumbs} /><ErrorBox error={data.error} retry={data.reload} /></div>;
  if (!data.data) return <Loading what="Comparing options" />;
  const { rows, layouts } = data.data;
  const pair = Math.min(Math.max(1, other), rows.length - 1);

  const report = async () => {
    setReporting(true);
    try {
      const images: Record<string, string[]> = {};
      rows.forEach((r, i) => { const shot = viewers.current[i]?.screenshot(); if (shot) images[r.option.id] = [shot]; });
      await download("/options/report", "options-report.pdf", { method: "POST", body: { option_ids: ids, images } });
    } catch (e) { toast.error(e); } finally { setReporting(false); }
  };

  const first = rows[0].metrics;
  const kpis: Kpi[] = [
    { label: "Capacity", icon: <Users />, get: (m) => m.capacity.total, fmt: (v) => fmtNum(v, 0), better: "high", digits: 0, unit: "" },
    { label: "Seats", icon: <Armchair />, get: (m) => m.capacity.seats, fmt: (v) => fmtNum(v, 0), better: "high", digits: 0, unit: "" },
    { label: "Free floor area", icon: <LandPlot />, get: (m) => m.free_area_m2, fmt: fmtArea, better: "high", digits: 1, unit: " m²" },
    { label: "Errors", icon: <CircleAlert />, get: (m) => m.violations.errors, fmt: (v) => fmtNum(v, 0), better: "low", digits: 0, unit: "" },
    { label: "Warnings", icon: <TriangleAlert />, get: (m) => m.violations.warnings, fmt: (v) => fmtNum(v, 0), better: "low", digits: 0, unit: "" },
    ...first.routes.map((rt, j): Kpi => ({
      label: `Walk: ${rt.name}`, icon: <Route />, get: (m) => m.routes[j]?.mean ?? null, fmt: (v) => (v === null ? "–" : `${fmtNum(v)} m`),
      better: "low", digits: 1, unit: " m",
    })),
    ...(first.sightlines.length ? [{
      label: `Can see the ${first.sightlines[0].target.toLowerCase()}`, icon: <Eye />, get: (m: Metrics) => m.sightlines[0]?.share ?? null,
      fmt: (v: number | null) => fmtPct(v), better: "high" as const, digits: 0, unit: " pts", scale: 100,
    }] : []),
    { label: "Evacuation time", icon: <DoorOpen />, get: (m) => m.egress[0]?.evacuation_s ?? null, fmt: (v) => (v === null ? "–" : `${Math.round(v)} s`), better: "low", digits: 0, unit: " s" },
  ];

  const view = (i: number, extra?: { ghost?: { layout: Layout; colors: Map<string, string> } | null; colors?: Map<string, string> }) => dim === "3d" ? (
    <Viewer3D ref={(h) => { viewers.current[i] = h; }} layout={layouts[i]} library={lib.data} mode="orbit" layers={{ violations: true }}
      violations={rows[i].violations} diffColors={extra?.colors ?? diffColors(rows[i].diff_vs_first)} ghost={extra?.ghost ?? removedGhosts[i]}
      camera={{ state: cam, onChange: setCam }} />
  ) : (
    <PlanCanvas layout={layouts[i]} library={lib.data} violations={rows[i].violations} diffColors={extra?.colors ?? diffColors(rows[i].diff_vs_first)} ghost={extra?.ghost ?? removedGhosts[i]} />
  );

  const onSwipeKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === "ArrowLeft" ? -0.05 : e.key === "ArrowRight" ? 0.05 : 0;
    if (!step) return;
    e.preventDefault();
    setSwipe((v) => Math.min(0.98, Math.max(0.02, v + step)));
  };

  return (
    <div className="page cmp-page">
      <PageHeader title="Compare options" icon={<GitCompareArrows />} crumbs={crumbs}
        subtitle={<span className="cmp-names">{rows.map((r, i) => <span key={r.option.id}>{i > 0 && <i aria-hidden="true">vs</i>}{r.option.name}</span>)}</span>}
        actions={can("export") ? (
          <button type="button" className="btn" disabled={reporting} onClick={report}>{reporting ? <span className="spin" /> : <FileDown />}Report PDF</button>
        ) : undefined} />

      <div className="cmp-controls">
        <Tabs<Mode> value={mode} onChange={setMode} tabs={[
          { id: "side", label: "Side by side", icon: <Columns2 /> },
          { id: "swipe", label: "Swipe", icon: <ArrowLeftRight /> },
          { id: "overlay", label: "Overlay", icon: <Layers2 /> },
        ]} />
        <Segmented label="View" value={dim} onChange={setDim} options={[{ id: "3d", label: "3D" }, { id: "2d", label: "Plan" }]} />
        {mode !== "side" && rows.length > 2 && (
          <label className="cmp-pick">
            <span className="small muted">{rows[0].option.name} vs</span>
            <select value={pair} onChange={(e) => setOther(Number(e.target.value))} aria-label="Option to compare with the reference">
              {rows.slice(1).map((r, i) => <option key={r.option.id} value={i + 1}>{r.option.name}</option>)}
            </select>
          </label>
        )}
        <span className="spacer" />
        <div className="cmp-legend" aria-label="Colour key">
          {LEGEND.map((l) => <span key={l.key} className="cmp-key" style={{ ["--c" as string]: DIFF_COLORS[l.key] }}>{l.label}</span>)}
          <span className="small muted">vs {rows[0].option.name}</span>
        </div>
      </div>

      {mode === "side" && (
        <div className="cmp-grid" style={{ ["--cols" as string]: rows.length }}>
          {rows.map((r, i) => (
            <VizCard key={r.option.id} className="cmp-view" hud={{
              tl: <Link to={`/options/${r.option.id}`} className={cx("chip cmp-name", i > 0 && "holo")} title="Open in the editor">{r.option.name}</Link>,
              bl: <DiffChips diff={r.diff_vs_first} />,
            }}>
              {view(i)}
            </VizCard>
          ))}
        </div>
      )}
      {mode === "swipe" && (
        <VizCard className="cmp-stage" hud={{
          tl: <span className="chip">{rows[0].option.name}</span>,
          tr: <span className="chip holo">{rows[pair].option.name}</span>,
          bl: <DiffChips diff={rows[pair].diff_vs_first} />,
        }}>
          <div className="cmp-layer">{view(0)}</div>
          <div className="cmp-layer" style={{ clipPath: `inset(0 0 0 ${swipe * 100}%)` }}>{view(pair)}</div>
          <div className="swipe-handle cmp-handle" role="slider" tabIndex={0} aria-label="Divider between the two options"
            aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(swipe * 100)} onKeyDown={onSwipeKey}
            style={{ left: `calc(${swipe * 100}% - 2px)` }}
            onPointerDown={(e) => {
              const host = (e.currentTarget.parentElement as HTMLElement).getBoundingClientRect();
              const move = (ev: PointerEvent) => setSwipe(Math.min(0.98, Math.max(0.02, (ev.clientX - host.left) / host.width)));
              const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
              window.addEventListener("pointermove", move);
              window.addEventListener("pointerup", up);
            }} />
        </VizCard>
      )}
      {mode === "overlay" && (
        <VizCard className="cmp-stage" hud={{
          tl: <span className="chip holo">{rows[pair].option.name}</span>,
          tr: <span className="chip cmp-ghostchip" style={{ ["--c" as string]: DIFF_COLORS.ghost }}>{rows[0].option.name} as grey ghost</span>,
          bl: <DiffChips diff={rows[pair].diff_vs_first} />,
        }}>
          {view(pair, { ghost: { layout: layouts[0], colors: new Map(layouts[0].objects.map((o) => [o.id, DIFF_COLORS.ghost])) } })}
        </VizCard>
      )}

      <Section solid className="cmp-numbers" title="Key numbers" subtitle={`The best value in each row is highlighted; small numbers show the difference to ${rows[0].option.name}.`}>
        <div className="scroll-x cmp-scroll">
          <table className="t cmp-table">
            <thead>
              <tr>
                <th>Metric</th>
                {rows.map((r, i) => (
                  <th key={r.option.id} className="num">
                    <Link to={`/options/${r.option.id}`}>{r.option.name}</Link>
                    {i === 0 && <span className="cmp-ref">reference</span>}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {kpis.map((k) => {
                const vals = rows.map((r) => k.get(r.metrics));
                const res = compareRow(vals, k.better);
                return (
                  <tr key={k.label}>
                    <td>
                      <span className="cmp-metric">{k.icon}{k.label}</span>
                      {k.better && <span className="cmp-better">{k.better === "high" ? "higher is better" : "lower is better"}</span>}
                    </td>
                    {vals.map((v, i) => {
                      const d = res.deltas[i];
                      const verdict = res.verdicts[i];
                      return (
                        <td key={i} className={cx("num", res.best.has(i) && "cmp-best")}>
                          <span className="cmp-val">{res.best.has(i) && <Trophy aria-label="best" />}{k.fmt(v)}</span>
                          {i > 0 && d !== null && verdict && verdict !== "same" && (
                            <span className={cx("cmp-delta", verdict)}>{fmtDelta(d * (k.scale ?? 1), k.digits, k.unit)}</span>
                          )}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Section>
    </div>
  );
}
