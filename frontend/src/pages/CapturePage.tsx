import { ArrowRight, Cpu, History, LayoutGrid, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useEffect, useMemo } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { api, forgetUpload, unfinishedUploads } from "../api/client";
import type { Scan, Space } from "../api/types";
import { AppPanel } from "../capture/AppPanel";
import { CAPTURE_METHODS, methodById, type CaptureMethod } from "../capture/methods";
import { PhotosPanel } from "../capture/PhotosPanel";
import { RecordPanel } from "../capture/RecordPanel";
import { ShootPanel } from "../capture/ShootPanel";
import { VideoPanel } from "../capture/VideoPanel";
import { Orbi } from "../components/brand";
import { SpaceShell } from "../components/SpaceShell";
import { Chip, EmptyState, Section, Skeleton } from "../components/ui";
import { fmtAgo, fmtBytes, plural } from "../lib/format";
import { useAsync, usePoll } from "../lib/hooks";
import { CaptureList } from "../space/CaptureList";
import { isActiveScan } from "../space/captures";
import { SpaceLoadError } from "../space/SpaceLoadError";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import "../capture/capture.css";
import "../space/space.css";

const methodLink = (m: CaptureMethod) => (m.id === "samples" ? "/samples" : `?method=${m.id}`);

function MethodCard({ method, index }: { method: CaptureMethod; index: number }) {
  const Icon = method.icon;
  return (
    <Link to={methodLink(method)} className={`card cap-method cap-tone-${method.tone}`} style={{ ["--i" as string]: index }}>
      {method.badge && <span className="cap-badge">{method.badge}</span>}
      <span className="cap-method-icon" aria-hidden="true"><Icon /></span>
      <span className="cap-method-title">{method.title}</span>
      <span className="cap-best">{method.best}</span>
      <span className="cap-method-text">{method.text}</span>
      <span className="cap-method-go">{method.id === "samples" ? "Open samples" : "Start"}<ArrowRight aria-hidden="true" /></span>
    </Link>
  );
}

/** Uploads this browser started for the space and did not finish, while the scan still waits for its files. */
function UnfinishedUploads({ spaceId, scans, onChanged }: { spaceId: string; scans: Scan[] | null; onChanged: () => void }) {
  const pending = useMemo(() => {
    if (!scans) return [];
    return unfinishedUploads(spaceId).filter((u) => scans.some((s) => s.id === u.scanId && s.status === "uploading"));
  }, [spaceId, scans]);
  useEffect(() => {
    // the browser's notes about uploads the server no longer waits for are dropped
    if (!scans) return;
    for (const u of unfinishedUploads(spaceId)) if (!scans.some((s) => s.id === u.scanId && s.status === "uploading")) forgetUpload(u.scanId);
  }, [spaceId, scans]);
  if (!pending.length) return null;
  return (
    <>
      {pending.map((u) => {
        const what = u.kind === "photo_set" ? plural(u.files, "photo") : u.kind === "video_upload" ? "a video" : plural(u.files, "file");
        const method = u.kind === "photo_set" ? "photos" : "video";
        return (
          <div key={u.scanId} className="info-box row wrap">
            <History className="box-icon" aria-hidden="true" />
            <span className="grow">
              An upload of <b>{what}</b> ({fmtBytes(u.bytes)}) from {fmtAgo(u.at)} didn't finish. Pick the same files again and it continues where it stopped.
            </span>
            <Link className="btn sm" to={`?method=${method}`}>Continue</Link>
            <button type="button" className="btn ghost sm" onClick={() => {
              forgetUpload(u.scanId);
              api.post(`/scans/${u.scanId}/cancel`).then(onChanged).catch(toast.error);
            }}><X />Discard</button>
          </div>
        );
      })}
    </>
  );
}

function MethodPanel({ method, space }: { method: CaptureMethod; space: Space }) {
  switch (method.id) {
    case "photos": return <PhotosPanel spaceId={space.id} />;
    case "video": return <VideoPanel spaceId={space.id} />;
    case "record": return <RecordPanel spaceId={space.id} />;
    case "shoot": return <ShootPanel spaceId={space.id} />;
    case "app": return <AppPanel space={space} />;
    default: return null;
  }
}

/**
 * Capture hub (`/spaces/:spaceId/capture`): six ways to bring a space into 3D — upload photos or a video, record or
 * take photos with this device, the phone app, or real sample data. `?method=` opens one of them inline. Every upload
 * ends in the scan's Pipeline Lab.
 */
export default function CapturePage() {
  const { spaceId = "" } = useParams();
  const [params] = useSearchParams();
  const method = methodById(params.get("method"));
  const can = useAuth((s) => s.can);
  const space = useAsync(() => api.get<Space>(`/spaces/${spaceId}`), [spaceId]);
  const scans = useAsync(() => api.get<Scan[]>(`/spaces/${spaceId}/scans`), [spaceId]);
  usePoll(() => scans.reload(), 4000, (scans.data || []).some(isActiveScan));

  if (space.error) return <SpaceLoadError error={space.error} retry={space.reload} />;
  const s = space.data;
  const allowed = can("scan:upload");
  const active = method && method.id !== "samples" ? method : null;
  return (
    <SpaceShell space={s} active="capture">
      {!allowed ? (
        <Section>
          <EmptyState art="photos" title="Capturing is up to your scanning team"
            actions={<Link className="btn holo" to="/samples">Explore real samples</Link>}>
            Ask a manager, planner or technician to capture this space. Meanwhile, the samples show what a capture turns into.
          </EmptyState>
        </Section>
      ) : active ? (
        <>
          <nav className="cap-switch" aria-label="Capture methods">
            <Link to="?" className="cap-switch-all"><LayoutGrid />All methods</Link>
            <span className="cap-switch-sep" aria-hidden="true" />
            {CAPTURE_METHODS.map((m) => {
              const Icon = m.icon;
              return (
                <Link key={m.id} to={methodLink(m)} className={m.id === active.id ? "active" : undefined} aria-current={m.id === active.id ? "page" : undefined}>
                  <Icon />{m.short}
                </Link>
              );
            })}
          </nav>
          <Section className={`cap-panel cap-tone-${active.tone}`}
            title={<><span className="cap-panel-icon" aria-hidden="true"><active.icon /></span>{active.title}</>}
            subtitle={active.best}>
            {s ? <MethodPanel method={active} space={s} /> : <Skeleton height={280} radius={22} />}
          </Section>
        </>
      ) : (
        <>
          <section className="card hero cap-hero">
            <div className="cap-hero-text">
              <h2>{s ? <>Bring <span className="text-gradient">{s.name}</span> into 3D</> : <Skeleton width={320} height={26} />}</h2>
              <p className="muted">
                Pick how you'd like to capture it. Every capture ends in the Pipeline Lab, where you can watch each step work on your
                real data — and see honestly how well it went.
              </p>
              <div className="cluster">
                <Chip icon={<ShieldCheck />}>People blurred automatically</Chip>
                <Chip icon={<Cpu />}>Processed on your server</Chip>
                <Chip icon={<RefreshCw />}>Uploads pick up where they stopped</Chip>
              </div>
            </div>
            <Orbi mood="wave" size={112} className="cap-hero-orbi" />
          </section>
          <UnfinishedUploads spaceId={spaceId} scans={scans.data} onChanged={scans.reload} />
          <div className="cap-grid stagger">
            {CAPTURE_METHODS.map((m, i) => <MethodCard key={m.id} method={m} index={i} />)}
          </div>
          {(scans.data?.length ?? 0) > 0 && (
            <Section title="Recent captures" subtitle="Open one to watch every processing step in the Pipeline Lab.">
              <CaptureList scans={scans.data!} onChanged={scans.reload} limit={3} />
            </Section>
          )}
        </>
      )}
    </SpaceShell>
  );
}
