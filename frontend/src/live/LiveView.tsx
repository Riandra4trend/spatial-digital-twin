import { Armchair, Cctv, CircleCheck, Flame, ListOrdered, ShieldCheck, Timer, TriangleAlert, Users } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import type { CameraFull } from "../api/cameras";
import type { Layout, LiveSnapshot } from "../api/types";
import { toPlanCamera } from "../cameras/model";
import { Chip, Section, StatTile, VizCard } from "../components/ui";
import { fmtAgo, fmtPct, plural } from "../lib/format";
import { useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { CameraStrip } from "./CameraStrip";
import { useLiveSocket, type LiveConnection } from "./useLiveSocket";

export const PRIVACY_NOTE = "Camera images stay on your server; only anonymous positions reach the twin. Previews are blurred and never stored.";

function StatusChips({ conn, snap, hasCameras, cameraLatency }: {
  conn: LiveConnection; snap: LiveSnapshot | null; hasCameras: boolean; cameraLatency: number | null;
}) {
  if (conn === "denied") return <span className="badge err">No access to live data</span>;
  if (conn === "connecting") return <span className="badge info shimmer">Connecting…</span>;
  if (conn === "closed") return <span className="badge err">Offline · reconnecting</span>;
  if (!snap) return <span className="badge info shimmer">Waiting for the first update…</span>;
  if (snap.stale) return <span className="badge warn" title="No camera has sent anything for 10 seconds">{hasCameras ? "Stale · no camera data" : "No cameras connected"}</span>;
  // The hub measures capture → twin lag of external feeds; server-side streams stamp their own processing delay.
  const lat = Math.max(snap.latency_ms ?? 0, cameraLatency ?? 0) || null;
  return (
    <>
      <span className="badge live">Live</span>
      {lat !== null && lat !== undefined && (
        <span className={`badge ${lat <= 1500 ? "" : "warn"}`} title="Delay between a camera seeing someone and the twin showing it">
          <Timer />{lat < 1000 ? `${Math.round(lat)} ms` : `${(lat / 1000).toFixed(1)} s`}
        </span>
      )}
    </>
  );
}

/** The live tab: the plan with people moving on it, plus people, tables, queues, alerts and camera previews. */
export function LiveView({ spaceId, layout, cameras, canManage }: {
  /** null while loading, undefined when the list could not be loaded. */
  spaceId: string; layout: Layout; cameras: CameraFull[] | null | undefined; canManage: boolean;
}) {
  const lib = useLibraryIndex();
  const navigate = useNavigate();
  const { snap, conn } = useLiveSocket(spaceId);
  const [showHeat, setShowHeat] = useState(false);
  const [showCoverage, setShowCoverage] = useState(true);
  const occupied = useMemo(() => new Set((snap?.occupied || []).map((o) => o.object_id)), [snap]);
  const tables = useMemo(() => layout.objects.filter((o) => o.seats > 0 && !["chair", "stool"].includes(o.category)).length, [layout]);
  const planCams = useMemo(() => (cameras || []).filter((c) => c.coverage?.length).map((c) => toPlanCamera(c)), [cameras]);
  const longest = useMemo(() => (snap?.queues || []).reduce<LiveSnapshot["queues"][number] | null>((m, q) => (!m || q.length > m.length ? q : m), null), [snap]);
  const hasCameras = (cameras?.length ?? 0) > 0;
  const cameraLatency = useMemo(() => {
    const lats = (cameras || []).filter((c) => c.stream?.state === "running" && c.stream.latency_ms).map((c) => c.stream!.latency_ms!);
    return lats.length ? Math.max(...lats) : null;
  }, [cameras]);
  const total = snap?.counts.total ?? null;
  const unknown = snap ? Math.max(0, snap.counts.total - snap.counts.customers - snap.counts.employees) : 0;
  const peopleHint = !snap ? "Waiting for the live feed…"
    : total === 0 ? (hasCameras ? "Nobody here right now. We'll show people the moment a camera sees them." : "Connect a camera to count people.")
      : `${plural(snap.counts.customers, "customer")} · ${snap.counts.employees} staff${unknown ? ` · ${unknown} unsure` : ""}`;
  const alerts = snap?.alerts || [];

  return (
    <div className="split-main live-split">
      <VizCard className="live-plan" hud={{
        tl: <StatusChips conn={conn} snap={snap} hasCameras={hasCameras} cameraLatency={cameraLatency} />,
        br: (
          <div className="hud-toggles">
            {planCams.length > 0 && (
              <button type="button" className="hud-toggle" aria-pressed={showCoverage} onClick={() => setShowCoverage((v) => !v)}>
                <Cctv />Camera views
              </button>
            )}
            <button type="button" className="hud-toggle" aria-pressed={showHeat} onClick={() => setShowHeat((v) => !v)}>
              <Flame />Density
            </button>
          </div>
        ),
      }}>
        <PlanCanvas layout={layout} library={lib.data} avatars={snap?.avatars} queues={snap?.queues} occupied={occupied}
          alerts={snap?.alerts} heat={showHeat ? snap?.heat || null : null} showLabels avatarSmoothing={250} avatarTrail={2.5}
          cameras={showCoverage ? planCams : undefined}
          onCameraClick={(id) => navigate(`/spaces/${spaceId}/cameras#cam-${id}`)} />
      </VizCard>

      <aside className="live-rail stack">
        <div className="live-stats">
          <StatTile tone="sunset" icon={<Users />} label="People inside" value={total ?? "–"} unit={total === null ? undefined : total === 1 ? "person" : "people"} hint={peopleHint} />
          <StatTile tone="holo" icon={<Armchair />} label="Tables occupied" value={tables ? `${occupied.size}/${tables}` : "–"}
            hint={tables ? fmtPct(occupied.size / tables) : "No tables on this plan"} />
          <StatTile tone={longest && longest.length >= 5 ? "warn" : "default"} icon={<ListOrdered />} label="Longest queue"
            value={longest ? longest.length : "–"} unit={longest ? "in line" : undefined} hint={longest ? longest.name : "No queue zones on this plan"} />
        </div>
        <div className="legend live-legend">
          <span style={{ ["--c" as string]: "var(--viz-avatar-customer)" }}>Customer</span>
          <span style={{ ["--c" as string]: "var(--viz-avatar-staff)" }}>Staff</span>
          <span style={{ ["--c" as string]: "var(--viz-avatar-unknown)" }}>Unsure</span>
          <span style={{ ["--c" as string]: "var(--viz-queue)" }}>Queue line</span>
        </div>

        <Section title={<>Alerts {alerts.length > 0 && <Chip tone="warn">{alerts.length}</Chip>}</>}>
          {alerts.length === 0 ? (
            <div className="live-calm"><CircleCheck />All calm — no alerts.</div>
          ) : (
            <div className="live-alerts">
              {alerts.slice(0, 8).map((a) => (
                <div key={a.id} className={`live-alert ${a.severity === "critical" ? "critical" : a.severity === "info" ? "info" : "warning"}`}>
                  <TriangleAlert />
                  <div className="live-alert-text">
                    <b>{a.message}</b>
                    <span className="small muted">{fmtAgo(a.t)}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Section>

        <CameraStrip spaceId={spaceId} cameras={cameras} canManage={canManage} />

        <p className="live-privacy"><ShieldCheck />{PRIVACY_NOTE} Overlapping cameras are fused into one person.</p>
      </aside>
    </div>
  );
}
