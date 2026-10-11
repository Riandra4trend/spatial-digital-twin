import { FileImage, FileText, RotateCcw, Upload } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "../api/client";
import type { Space, Vec2 } from "../api/types";
import { Chip, ErrorBox, Field, Modal, Section, Segmented, StatusBadge } from "../components/ui";
import { fmtDate } from "../lib/format";
import { useAsync, usePoll } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";

/** `GET /spaces/{id}/floorplans` item (only the fields the UI reads). */
interface FloorPlan {
  id: string;
  kind: string;
  status: string;
  error?: string | null;
  created_at: string;
  image_url?: string | null;
  result?: {
    image?: { width: number; height: number };
    dxf?: { units?: string; walls?: unknown[]; openings?: unknown[] };
    classical?: { segments?: Segment[]; walls?: Segment[] };
    gemini?: { walls: Segment[]; scale_hint?: { label: string; meters: number } };
    gemini_error?: string;
  } | null;
}
interface Segment { x1: number; y1: number; x2: number; y2: number; thickness_px?: number }

function planSummary(p: FloorPlan): string {
  const r = p.result;
  if (r?.dxf) return `${r.dxf.walls?.length ?? 0} walls`;
  if (r?.classical) {
    const n = (r.classical.segments || r.classical.walls || []).length;
    return `${n} wall segments${r.gemini ? ` · AI: ${r.gemini.walls.length}` : ""}`;
  }
  return "";
}

/** Imported floor plans (PNG / PDF / DXF): wall detection status, and "Use…" to turn one into a twin. */
export function FloorPlansSection({ space, onApplied }: { space: Space; onApplied: () => void }) {
  const can = useAuth((s) => s.can);
  const plans = useAsync(() => api.get<FloorPlan[]>(`/spaces/${space.id}/floorplans`), [space.id]);
  const [applying, setApplying] = useState<FloorPlan | null>(null);
  const [busy, setBusy] = useState(false);
  usePoll(() => plans.reload(), 2500, (plans.data || []).some((p) => p.status === "processing" || p.status === "queued"));
  if (!can("option:edit")) return null;
  const onFile = async (f: File | undefined) => {
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    setBusy(true);
    try {
      await api.post(`/spaces/${space.id}/floorplans`, fd);
      toast.info("Floor plan uploaded — finding the walls");
      plans.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  const list = plans.data || [];
  return (
    <Section id="floorplans" title="Floor plans" subtitle="Import an existing plan to draw on it, or turn it into a twin." actions={
      <label className={`btn${busy ? " disabled" : ""}`}>
        {busy ? <span className="spin" /> : <Upload />}Import PNG, PDF or DXF
        <input type="file" className="visually-hidden" accept=".png,.jpg,.jpeg,.pdf,.dxf" disabled={busy} onChange={(e) => {
          void onFile(e.target.files?.[0]);
          e.target.value = "";
        }} />
      </label>
    }>
      <ErrorBox error={plans.error} retry={plans.reload} />
      {list.length === 0 ? (
        !plans.loading && <p className="small muted section-empty">No plans yet. A dimensioned drawing or a DXF from the architect works best.</p>
      ) : (
        <ul className="plan-list">
          {list.map((p) => (
            <li key={p.id} className="plan-row">
              <span className="plan-icon" aria-hidden="true">{p.kind === "pdf" || p.kind === "dxf" ? <FileText /> : <FileImage />}</span>
              <span className="plan-main">
                <b>{p.kind.toUpperCase()} plan</b>
                <span className="small muted">{fmtDate(p.created_at)}{planSummary(p) ? ` · ${planSummary(p)}` : ""}</span>
                {p.error && <span className="small text-err">{p.error}</span>}
              </span>
              <StatusBadge status={p.status} />
              {p.status === "ready" && <button type="button" className="btn sm" onClick={() => setApplying(p)}>Use…</button>}
            </li>
          ))}
        </ul>
      )}
      {applying && <ApplyPlanDialog plan={applying} onClose={() => setApplying(null)} onDone={() => { onApplied(); setApplying(null); }} />}
    </Section>
  );
}

function ApplyPlanDialog({ plan, onClose, onDone }: { plan: FloorPlan; onClose: () => void; onDone: () => void }) {
  const nav = useNavigate();
  const isDxf = plan.kind === "dxf";
  const [source, setSource] = useState<"classical" | "gemini">("classical");
  const [pts, setPts] = useState<Vec2[]>([]);
  const [meters, setMeters] = useState(5);
  const [busy, setBusy] = useState(false);
  const img = plan.result?.image;
  const segs: Segment[] = (source === "gemini" ? plan.result?.gemini?.walls : (plan.result?.classical?.segments || plan.result?.classical?.walls)) || [];
  const apply = async () => {
    setBusy(true);
    try {
      const body: Record<string, unknown> = { target: "new_twin", source };
      if (!isDxf) {
        if (pts.length !== 2) throw new Error("Click two points on the plan whose real distance you know");
        body.reference = { p1: pts[0], p2: pts[1], meters };
      }
      const r = await api.post(`/floorplans/${plan.id}/apply`, body);
      toast.success("Floor plan imported as a new twin");
      onDone();
      if (r.baseline_option_id) nav(`/options/${r.baseline_option_id}`);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  const ready = isDxf || pts.length === 2;
  return (
    <Modal title="Use floor plan" size="lg" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={busy || !ready || !(meters > 0)} onClick={apply}>{busy && <span className="spin" />}Create twin from plan</button>
    </>}>
      {isDxf ? (
        <p>Units are read from the file ({plan.result?.dxf?.units ?? "unknown"}): {plan.result?.dxf?.walls?.length ?? 0} walls and {plan.result?.dxf?.openings?.length ?? 0} openings will be imported.</p>
      ) : (
        <>
          <p className="small muted">Click two points on the plan whose real distance you know (for example both ends of a dimensioned wall), then enter that distance.</p>
          <div className="cluster">
            {plan.result?.gemini && (
              <Segmented label="Wall source" value={source} onChange={setSource}
                options={[{ id: "classical", label: "Classic detector" }, { id: "gemini", label: "AI proposal" }]} />
            )}
            <Field label="Real distance (m)">
              <input type="number" step={0.01} min={0.1} value={meters} onChange={(e) => setMeters(Number(e.target.value))} className="plan-meters" />
            </Field>
            <button type="button" className="btn sm" onClick={() => setPts([])} disabled={!pts.length}><RotateCcw />Reset points</button>
            <Chip tone={pts.length === 2 ? "ok" : "default"}>{pts.length}/2 points</Chip>
          </div>
          {plan.result?.gemini_error && <span className="small muted">AI proposal unavailable: {plan.result.gemini_error}</span>}
          {img && plan.image_url && (
            <div className="plan-canvas">
              <svg viewBox={`0 0 ${img.width} ${img.height}`} role="img" aria-label="Floor plan: click two reference points"
                onClick={(e) => {
                  const r = (e.currentTarget as SVGSVGElement).getBoundingClientRect();
                  const p: Vec2 = [((e.clientX - r.left) / r.width) * img.width, ((e.clientY - r.top) / r.height) * img.height];
                  setPts((q) => (q.length >= 2 ? [p] : [...q, p]));
                }}>
                <image href={plan.image_url} width={img.width} height={img.height} />
                {segs.map((s, i) => (
                  <line key={i} x1={s.x1} y1={s.y1} x2={s.x2} y2={s.y2} stroke="var(--viz-sel)" strokeWidth={Math.max(2, (s.thickness_px || 4) * 0.6)} strokeOpacity={0.6} />
                ))}
                {pts.length === 2 && <line x1={pts[0][0]} y1={pts[0][1]} x2={pts[1][0]} y2={pts[1][1]} stroke="var(--viz-guide)" strokeWidth={img.width / 380} strokeDasharray={`${img.width / 120} ${img.width / 200}`} />}
                {pts.map((p, i) => <circle key={i} cx={p[0]} cy={p[1]} r={img.width / 110} fill="var(--viz-guide)" stroke="#FFFFFF" strokeWidth={img.width / 600} />)}
              </svg>
            </div>
          )}
          {plan.result?.gemini?.scale_hint && (
            <span className="small muted">The AI read a dimension: {plan.result.gemini.scale_hint.label} = {plan.result.gemini.scale_hint.meters} m (check it before using it).</span>
          )}
        </>
      )}
    </Modal>
  );
}
