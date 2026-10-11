import {
  AppWindow,
  Ban,
  CheckCheck,
  CircleCheck,
  Cloud,
  Crosshair,
  DoorOpen,
  FlaskConical,
  Info,
  PencilRuler,
  Rocket,
  Ruler,
  ScanSearch,
  Sparkles,
  TriangleAlert,
  Undo2,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { Layout, LayoutObject, Option, Scan, Space, Twin, TwinObject } from "../api/types";
import { celebrate } from "../components/celebrate";
import { iconFor, SCAN_KIND_ICON } from "../components/icons";
import { Confirm, EmptyState, ErrorBox, Field, IconButton, Loading, NumberInput, PageHeader, Section, Segmented, Skeleton, StatusBadge, VizCard } from "../components/ui";
import { sentence, twinLayerAvailability } from "../editor/editorModel";
import { fmtNum, fmtPct, plural } from "../lib/format";
import { useAsync, useLibrary, useLibraryIndex } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { Viewer3D } from "../viewer/Viewer3D";
import "../editor/review.css";

const CATEGORIES = ["table", "chair", "stool", "sofa", "booth", "counter", "checkout", "shelf", "rack", "pallet", "stage", "screen",
  "fridge", "display", "desk", "cabinet", "plant", "bin", "machine", "barrier", "decor", "floor_finish", "other"];

const SCAN_KIND_LABEL: Record<string, string> = { phone_capture: "AR capture", video_upload: "walkthrough video", photo_set: "photo set" };

type Filter = "all" | "verify" | "pending";

const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

function toLayoutObject(o: TwinObject): LayoutObject {
  return {
    id: o.object_key, level: o.pose.level || "L0", library_id: o.library_id, category: o.category, label: o.label,
    position: [o.pose.x, o.pose.y], elevation: Math.max(o.pose.z || 0, 0), rotation: o.pose.rotation, size: o.size, shape: o.shape,
    seats: 0, source: "detected", confidence: o.confidence, material: o.detection?.color ? { color: o.detection.color } : null,
    scan_block: o.detection?.scan_block || null,
  };
}

/** 403 from the review endpoints means "not for your role", which the page explains instead of failing. */
const forbidden = (e: unknown) => e instanceof ApiError && e.status === 403;

export default function ReviewPage() {
  const { twinId } = useParams();
  const nav = useNavigate();
  const can = useAuth((s) => s.can);
  const twin = useAsync(() => api.get<Twin>(`/twins/${twinId}`), [twinId]);
  const objs = useAsync(() => api.get<TwinObject[]>(`/twins/${twinId}/objects`), [twinId]);
  const scanList = useAsync(() => api.get<{ id: string; kind: string }[]>(`/twins/${twinId}/scans`).catch((e) => (forbidden(e) ? [] : Promise.reject(e))), [twinId]);
  const firstScan = scanList.data?.[0]?.id;
  const scan = useAsync(async () => (firstScan ? api.get<Scan & { lab_verdict?: { level?: string } | null }>(`/scans/${firstScan}`) : null), [firstScan]);
  const spaceId = twin.data?.space_id;
  const space = useAsync(async () => (spaceId ? api.get<Space>(`/spaces/${spaceId}`) : null), [spaceId]);
  const published = twin.data?.status === "published";
  const options = useAsync(async () => (published ? api.get<Option[]>(`/twins/${twinId}/options`) : []), [twinId, published]);
  const lib = useLibraryIndex();
  const libItems = useLibrary(twin.data?.layout?.space_type);
  const [sel, setSel] = useState<string | null>(null);
  const [focus, setFocus] = useState<[number, number] | null>(null);
  const [scalePts, setScalePts] = useState<[number, number, number][]>([]);
  const [picking, setPicking] = useState(false);
  const [trueLen, setTrueLen] = useState(1);
  const [layers, setLayers] = useState({ photoreal: true, points: false });
  const [publishing, setPublishing] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  const [busy, setBusy] = useState(false);

  const preview: Layout | null = useMemo(() => {
    if (!twin.data) return null;
    return { ...twin.data.layout, objects: (objs.data || []).filter((o) => o.status !== "rejected").map(toLayoutObject) };
  }, [twin.data, objs.data]);

  if (twin.error) {
    return (
      <div className="page">
        <ErrorBox error={twin.error instanceof ApiError && twin.error.status === 404 ? "This twin no longer exists, or you don't have access to it." : twin.error} retry={twin.reload} />
      </div>
    );
  }
  if (!twin.data || !preview) return <Loading what="Loading the scan" />;
  const t = twin.data;
  const report = t.dimension_report || {};
  const mayReview = can("scan:review");
  const editable = t.status === "review" && mayReview;
  const list = objs.data || [];
  const selected = list.find((o) => o.id === sel) || null;
  const has = twinLayerAvailability(t.asset_urls, null);
  const baseline = (options.data || []).find((o) => o.is_baseline) ?? options.data?.[0];
  const sc = scan.data;
  const KindIcon = iconFor(SCAN_KIND_ICON, sc?.kind ?? scanList.data?.[0]?.kind, ScanSearch);
  const fromScan = t.source === "scan" || !!firstScan;
  const sourceText = fromScan ? `from a ${SCAN_KIND_LABEL[sc?.kind ?? scanList.data?.[0]?.kind ?? ""] ?? "scan"}` : t.source === "floorplan" ? "from a floor plan" : "drawn by hand";
  const counts = { all: list.length, verify: list.filter((o) => o.verify).length, pending: list.filter((o) => o.status === "pending").length };
  const shown = list.filter((o) => filter === "all" || (filter === "verify" ? o.verify : o.status === "pending"));
  const q = (sc?.quality || {}) as { score?: number; warnings?: { code: string; message: string; hint?: string }[] };
  const measured = scalePts.length === 2 ? Math.hypot(scalePts[0][0] - scalePts[1][0], scalePts[0][1] - scalePts[1][1], scalePts[0][2] - scalePts[1][2]) : null;

  const pick = (o: TwinObject | null) => {
    setSel(o?.id ?? null);
    if (o) setFocus([o.pose.x, o.pose.y]); // eases the 3D camera towards the item
  };
  const patch = async (o: TwinObject, body: Record<string, unknown>) => {
    try {
      const r = await api.patch<TwinObject>(`/twins/${t.id}/objects/${o.id}`, body);
      objs.setData(list.map((x) => (x.id === o.id ? r : x)));
      twin.reload();
    } catch (e) { toast.error(e); }
  };
  const confirmConfident = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ confirmed: number }>(`/twins/${t.id}/objects/confirm`, {}, { min_confidence: 0.7 });
      toast.success(r.confirmed ? `Confirmed ${plural(r.confirmed, "item")} the scan was sure about` : "Nothing left above 70% confidence");
      objs.reload();
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  };
  const applyScale = async () => {
    if (scalePts.length !== 2) return;
    try {
      const r = await api.post<Twin>(`/twins/${t.id}/scale`, { p1: scalePts[0], p2: scalePts[1], true_length_m: trueLen });
      twin.setData(r);
      objs.reload();
      setScalePts([]);
      setPicking(false);
      toast.success("Scale corrected — every dimension was updated");
    } catch (e) { toast.error(e); }
  };

  const actions = (
    <>
      {firstScan && (
        <Link className="btn ghost" to={`/scans/${firstScan}`}><FlaskConical />How it was processed</Link>
      )}
      {editable && <button type="button" className="btn" disabled={busy || !counts.pending} onClick={confirmConfident}><CheckCheck />Confirm all ≥ 70%</button>}
      {editable && <button type="button" className="btn primary" onClick={() => setPublishing(true)}><Rocket />Publish twin</button>}
      {!editable && baseline && <Link className="btn primary" to={`/options/${baseline.id}`}><PencilRuler />Open in editor</Link>}
    </>
  );

  return (
    <div className="page rv-page">
      <PageHeader title={fromScan ? "Review the scan" : "Review the twin"} icon={<KindIcon />}
        crumbs={[{ label: "Spaces", to: "/" }, { label: space.data?.name ?? "Space", to: `/spaces/${t.space_id}` }, { label: "Review" }]}
        subtitle={<span className="rv-sub">Twin v{t.version} · {sourceText} <StatusBadge status={t.status} /></span>}
        actions={actions} />

      {t.status === "review" && !mayReview && (
        <div className="info-box row"><ScanSearch className="box-icon" />Only planners, managers and technicians can confirm items and publish this twin.</div>
      )}
      {!fromScan && (
        <div className="info-box row"><Sparkles className="box-icon" />This twin was {sourceText}, so there is nothing detected to review. Open it in the editor to change the layout.</div>
      )}
      {(q.warnings?.length ?? 0) > 0 && (
        <div className="warn-box rv-quality">
          <div className="row"><TriangleAlert className="box-icon" /><b>Capture quality {q.score ?? "–"}/100</b></div>
          <ul>{q.warnings!.map((w) => <li key={w.code}>{w.message}{w.hint && <span className="muted"> — {w.hint}</span>}</li>)}</ul>
        </div>
      )}

      <div className="split-main rv-split">
        <VizCard className="rv-viewer" hud={{
          tl: (has.splat || has.points) ? (
            <>
              {has.splat && (
                <button type="button" className={cx("chip rv-layer", layers.photoreal && "holo")} aria-pressed={layers.photoreal}
                  onClick={() => setLayers({ ...layers, photoreal: !layers.photoreal })}><Sparkles />Photoreal</button>
              )}
              {has.points && (
                <button type="button" className={cx("chip rv-layer", layers.points && "holo")} aria-pressed={layers.points}
                  onClick={() => setLayers({ ...layers, points: !layers.points })}><Cloud />Points</button>
              )}
            </>
          ) : undefined,
          tr: picking ? <span className="chip holo"><Crosshair />Click point {Math.min(scalePts.length + 1, 2)} of 2 on the floor</span>
            : selected ? <span className="chip rv-selchip">{itemName(selected, lib.data)}<button type="button" aria-label="Clear the selection" onClick={() => pick(null)}><X /></button></span>
              : undefined,
          bl: list.length > 0 && !picking ? <span className="chip rv-hint">Click an item in 3D or in the list to check it</span> : undefined,
        }}>
          <Viewer3D layout={preview} library={lib.data} mode="orbit" selection={selected ? [selected.object_key] : []} focus={focus}
            layers={{ photoreal: has.splat && layers.photoreal, points: has.points && layers.points, zones: false }} assets={{ ...t.assets, urls: t.asset_urls }} onError={toast.error}
            measures={scalePts.length === 2 ? [{ id: "scale", kind: "distance", points: scalePts, value: measured || 0 }] : []}
            onObjectClick={(o) => pick(list.find((x) => x.object_key === o.id) || null)}
            onPick={picking ? (p) => setScalePts((s) => (s.length >= 2 ? [p] : [...s, p])) : undefined} />
        </VizCard>

        <div className="stack rv-side">
          {selected && (
            <Section className="rv-item-card" title={itemName(selected, lib.data)}
              subtitle={<>{sentence(selected.category)} · {fmtPct(selected.confidence)} sure{selected.verify ? " · worth a check" : ""}</>}
              actions={<><StatusBadge status={selected.status} /><IconButton icon={<X />} label="Close" variant="ghost" size="sm" onClick={() => pick(null)} /></>}>
              {selected.crop_urls[0]
                ? <img className="rv-crop" src={selected.crop_urls[0]} alt={`What the scan saw for this ${selected.category}`} />
                : <div className="rv-crop rv-crop-empty"><ScanSearch />No photo of this item</div>}
              {selected.detection?.label_suggestion && (
                <p className="small muted rv-suggest"><Sparkles />Looks like {String(selected.detection.label_suggestion.label)} (suggested by {String(selected.detection.label_suggestion.engine)})</p>
              )}
              <fieldset className="rv-fields" disabled={!editable}>
                <div className="rv-grid2">
                  <Field label="Class"><select value={selected.category} onChange={(e) => patch(selected, { category: e.target.value, library_id: null })}>
                    {CATEGORIES.map((c) => <option key={c} value={c}>{sentence(c)}</option>)}</select></Field>
                  <Field label="Library item"><select value={selected.library_id || ""} onChange={(e) => patch(selected, { library_id: e.target.value || null })}>
                    <option value="">Keep the scanned shape</option>
                    {(libItems.data || []).filter((i) => i.category === selected.category).map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
                  </select></Field>
                </div>
                <div className="rv-grid3">
                  {(["Width", "Depth", "Height"] as const).map((lbl, k) => (
                    <Field key={lbl} label={`${lbl} (m)`}><NumberInput value={selected.size[k]} min={0.02} max={100}
                      onCommit={(v) => { const s = [...selected.size] as [number, number, number]; s[k] = v; patch(selected, { size: s }); }} /></Field>
                  ))}
                </div>
              </fieldset>
              {editable && (
                <div className="row wrap">
                  {selected.status !== "confirmed" && <button type="button" className="btn sm primary" onClick={() => patch(selected, { status: "confirmed" })}><CircleCheck />Looks right</button>}
                  {selected.status !== "rejected" && <button type="button" className="btn sm danger" onClick={() => patch(selected, { status: "rejected" })}><Ban />Not an object</button>}
                  {(selected.status === "rejected" || selected.status === "confirmed") && (
                    <button type="button" className="btn sm ghost" onClick={() => patch(selected, { status: "pending" })}><Undo2 />Undo</button>
                  )}
                </div>
              )}
              <p className="xsmall muted">Corrections are kept as training examples, so the detector gets better over time.</p>
            </Section>
          )}

          <Section title="Dimensions" subtitle={`Scale from ${sentence(String(report.scale_source || t.scale_source || "unknown")).toLowerCase()} · expected error ±${fmtPct(report.expected_error ?? 0.05)}`}>
            {(report.rooms || []).length === 0 && <p className="small muted">No rooms were measured.</p>}
            {(report.rooms || []).map((r) => {
              const check = r.length.verify || r.width.verify || r.height.verify;
              return (
                <div key={r.id} className={cx("rv-room", check && "check")}>
                  <div className="rv-room-head">
                    <b>{r.name}</b>
                    {check ? <span className="chip warn"><TriangleAlert />Please check</span> : <span className="xsmall muted">{fmtPct(r.length.confidence)} sure</span>}
                  </div>
                  <div className="rv-dims">
                    <span><small>Size</small><b className="mono">{fmtNum(r.length.value, 2)} × {fmtNum(r.width.value, 2)} m</b></span>
                    <span><small>Height</small><b className="mono">{fmtNum(r.height.value, 2)} m</b></span>
                    <span><small>Floor</small><b className="mono">{fmtNum(r.floor_area.value, 1)} m²</b></span>
                  </div>
                </div>
              );
            })}
            {(report.openings || []).length > 0 && (
              <div className="cluster rv-openings">
                {(report.openings || []).map((o) => (
                  <span key={o.id} className="chip">{o.kind === "window" ? <AppWindow /> : <DoorOpen />}{sentence(o.kind)} {fmtNum(o.width.value, 2)} m{o.is_exit ? " · fire exit" : ""}</span>
                ))}
              </div>
            )}
            {editable && (
              <div className="rv-scale">
                <div className="panel-title"><Ruler />Fix the scale with one tape measurement</div>
                <p className="small muted">Click two points on the floor whose distance you measured, such as both ends of a wall or counter. Every dimension is corrected to about ±2%.</p>
                <div className="rv-scale-row">
                  <button type="button" className={cx("btn sm", picking && "active")} onClick={() => { setPicking(!picking); setScalePts([]); }}>
                    <Crosshair />{picking ? "Picking… (click to stop)" : "Pick 2 points"}
                  </button>
                  {measured !== null && <span className="chip">Measured <b className="num">{fmtNum(measured, 3)} m</b></span>}
                </div>
                <div className="rv-scale-row">
                  <Field label="True length (m)"><input type="number" step={0.001} min={0.05} value={trueLen} onChange={(e) => setTrueLen(Number(e.target.value))} /></Field>
                  <button type="button" className="btn sm primary" disabled={scalePts.length !== 2 || !(trueLen > 0)} onClick={applyScale}>Apply scale</button>
                </div>
              </div>
            )}
            {editable && <DoorFlags twin={t} onSaved={(n) => twin.setData(n)} />}
          </Section>

          <Section title="Detected items" subtitle={list.length ? `${plural(list.length, "item")} · ${counts.pending} still to review` : undefined}
            actions={list.length > 0 ? (
              <Segmented label="Show" value={filter} onChange={setFilter} options={[
                { id: "all", label: `All ${counts.all}` }, { id: "verify", label: `Check ${counts.verify}` }, { id: "pending", label: `To do ${counts.pending}` },
              ]} />
            ) : undefined}>
            {objs.error && (forbidden(objs.error)
              ? <p className="small muted">Your role can't review detected items.</p>
              : <ErrorBox error={objs.error} retry={objs.reload} />)}
            {objs.loading && !objs.data && <div className="col"><Skeleton height={44} /><Skeleton height={44} /><Skeleton height={44} /></div>}
            {objs.data && list.length === 0 && (
              <EmptyState art="twin" title={fromScan ? "No furniture detected" : "Nothing to review"}>
                {fromScan
                  ? "The scan didn't find any furniture. You can add items in the editor after publishing."
                  : "Drawn twins have no detected items. Everything you place in the editor is already exact."}
              </EmptyState>
            )}
            {list.length > 0 && shown.length === 0 && <p className="small muted">Nothing here — {filter === "verify" ? "no item needs a second look" : "every item is reviewed"}.</p>}
            {shown.length > 0 && (
              <ul className="rv-items">
                {shown.map((o) => (
                  <li key={o.id}>
                    <button type="button" className={cx("rv-item", sel === o.id && "sel", o.status)} aria-pressed={sel === o.id} onClick={() => pick(sel === o.id ? null : o)}>
                      <span className={cx("rv-dot", o.status)} aria-hidden="true" />
                      <span className="grow rv-item-text">
                        <span className="rv-item-name">{itemName(o, lib.data)}{o.verify && <TriangleAlert className="rv-verify" aria-label="worth a check" />}</span>
                        <span className="rv-item-dims">{o.size.map((v) => v.toFixed(2)).join(" × ")} m · {fmtPct(o.confidence)}</span>
                      </span>
                      <StatusBadge status={o.status} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Section>
        </div>
      </div>

      {publishing && (
        <Confirm title="Publish the twin?" confirmLabel="Publish" onClose={() => setPublishing(false)}
          text={<p>Items you haven't reviewed are kept as detected. The published twin becomes the as-built starting point for layout options.</p>}
          onConfirm={async () => {
            const r = await api.post<{ baseline_option_id: string }>(`/twins/${t.id}/publish`);
            celebrate();
            toast.success("Your twin is ready! ✨");
            nav(`/options/${r.baseline_option_id}`);
          }} />
      )}
    </div>
  );
}

function itemName(o: TwinObject, lib: Map<string, { name: string }> | null): string {
  if (o.library_id) return lib?.get(o.library_id)?.name || sentence(o.category);
  return o.label || `${sentence(o.category)} (scanned shape)`;
}

/** Mark which detected doors are the entrance and fire exits (needed for routes and egress checks). */
function DoorFlags({ twin, onSaved }: { twin: Twin; onSaved: (t: Twin) => void }) {
  const ops = twin.layout.openings.filter((o) => o.kind !== "window");
  const toggle = async (id: string, key: "is_entrance" | "is_exit") => {
    const layout = structuredClone(twin.layout);
    const op = layout.openings.find((o) => o.id === id)!;
    op[key] = !op[key];
    try { onSaved(await api.put<Twin>(`/twins/${twin.id}/architecture`, { layout })); } catch (e) { toast.error(e); }
  };
  return (
    <div className="rv-doors">
      <div className="panel-title"><DoorOpen />Doors</div>
      {!ops.length && <p className="small muted">No doors were detected. You can add them in the editor after publishing.</p>}
      {ops.map((o, i) => (
        <div key={o.id} className="rv-door">
          <span className="grow small">{sentence(o.kind)} {i + 1} · <span className="num">{o.width.toFixed(2)} m</span>{o.confidence ? <span className="muted"> · {fmtPct(o.confidence)}</span> : null}</span>
          <label className="row small"><input type="checkbox" checked={o.is_entrance} onChange={() => toggle(o.id, "is_entrance")} />Entrance</label>
          <label className="row small"><input type="checkbox" checked={o.is_exit} onChange={() => toggle(o.id, "is_exit")} />Fire exit</label>
        </div>
      ))}
      {ops.length > 0 && <p className="xsmall muted"><Info className="rv-inline" />Walking routes and evacuation checks use these flags.</p>}
    </div>
  );
}
