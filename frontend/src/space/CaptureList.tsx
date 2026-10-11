import { ArrowRight, ClipboardCheck, Ellipsis, FlaskConical, RotateCw, Square, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api, forgetUpload } from "../api/client";
import type { Scan } from "../api/types";
import { iconFor, SCAN_KIND_ICON } from "../components/icons";
import { Chip, Confirm, Popover, ProgressRing } from "../components/ui";
import { fmtAgo } from "../lib/format";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { captureState, captureTitle, KIND_LABEL } from "./captures";

const thumbCache = new Map<string, Promise<string | null>>();

/** First stored keyframe of a scan (people masked, faces blurred server-side), only when the scan has any. */
function useScanThumb(scan: Scan): string | null {
  const has = Array.isArray(scan.quality?.thumbnails) && scan.quality.thumbnails.length > 0;
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!has) return;
    let alive = true;
    let p = thumbCache.get(scan.id);
    if (!p) {
      p = api.get<{ frames: { url: string }[] }>(`/scans/${scan.id}/frames`).then((r) => r.frames[0]?.url ?? null).catch(() => null);
      thumbCache.set(scan.id, p);
    }
    p.then((u) => alive && setUrl(u));
    return () => {
      alive = false;
    };
  }, [scan.id, has]);
  return url;
}

function CaptureThumb({ scan }: { scan: Scan }) {
  const url = useScanThumb(scan);
  const [broken, setBroken] = useState(false);
  const Icon = iconFor(SCAN_KIND_ICON, scan.kind);
  return (
    <span className={`capture-thumb kind-${scan.kind}`} aria-hidden="true">
      {url && !broken ? <img src={url} alt="" loading="lazy" onError={() => setBroken(true)} /> : <Icon />}
    </span>
  );
}

function CaptureMenu({ scan, onChanged, onDelete }: { scan: Scan; onChanged: () => void; onDelete: () => void }) {
  const can = useAuth((s) => s.can);
  const act = (path: string, done: string) => api.post(path).then(() => {
    toast.success(done);
    onChanged();
  }).catch(toast.error);
  const items = [
    ["failed", "cancelled"].includes(scan.status) && !scan.data_deleted_at && can("scan:upload") && (
      <button key="retry" type="button" className="menu-item" onClick={() => act(`/scans/${scan.id}/retry`, "Processing again")}><RotateCw />Process again</button>
    ),
    ["queued", "processing"].includes(scan.status) && can("scan:upload") && (
      <button key="cancel" type="button" className="menu-item" onClick={() => act(`/scans/${scan.id}/cancel`, "Stopping the processing")}><Square />Stop processing</button>
    ),
    scan.status === "uploading" && can("scan:upload") && (
      <button key="discard" type="button" className="menu-item" onClick={() => {
        forgetUpload(scan.id);
        act(`/scans/${scan.id}/cancel`, "Upload discarded");
      }}><X />Discard upload</button>
    ),
    !scan.data_deleted_at && can("scan:delete") && (
      <button key="delete" type="button" className="menu-item danger" onClick={onDelete}><Trash2 />Delete raw data…</button>
    ),
  ].filter(Boolean);
  if (!items.length) return null;
  return (
    <Popover role="menu" align="end" label="Capture actions" trigger={<button type="button" className="btn ghost icon sm" aria-label={`More actions for ${captureTitle(scan)}`}><Ellipsis /></button>}>
      {(close) => <div className="menu" onClick={close}>{items}</div>}
    </Popover>
  );
}

/**
 * Captures of a space, newest first: kind icon or thumbnail, title, Lab verdict or live progress, and a link to the
 * scan's Pipeline Lab. `limit` shows the newest few with a "Show all" toggle.
 */
export function CaptureList({ scans, onChanged, limit }: { scans: Scan[]; onChanged: () => void; limit?: number }) {
  const can = useAuth((s) => s.can);
  const [all, setAll] = useState(false);
  const [deleting, setDeleting] = useState<Scan | null>(null);
  const shown = limit && !all ? scans.slice(0, limit) : scans;
  return (
    <>
      <ul className="capture-list stagger">
        {shown.map((scan, i) => {
          const st = captureState(scan);
          const review = scan.status === "review" && !!scan.twin_id && can("scan:review");
          return (
            <li key={scan.id} className={`capture-row${review ? " has-review" : ""}`} style={{ ["--i" as string]: i }}>
              <Link to={`/scans/${scan.id}`} className="capture-link" aria-label={`${captureTitle(scan)} — open the Pipeline Lab`}>
                <CaptureThumb scan={scan} />
                <span className="capture-main">
                  <span className="capture-title">{captureTitle(scan)}</span>
                  <span className="capture-meta">
                    {KIND_LABEL[scan.kind] ?? scan.kind} · {fmtAgo(scan.created_at)}
                  </span>
                  {st.detail && <span className={`capture-detail${st.tone === "err" ? " text-err" : ""}`}>{st.detail}</span>}
                </span>
              </Link>
              <span className="capture-status">
                {st.busy && scan.status === "processing"
                  ? <ProgressRing value={scan.progress} size={34} stroke={4} tone="holo"><span className="visually-hidden">{Math.round(scan.progress * 100)}%</span></ProgressRing>
                  : null}
                <Chip tone={st.tone}>{st.label}</Chip>
              </span>
              <span className="capture-actions">
                {review && <Link className="btn sm" to={`/twins/${scan.twin_id}/review`}><ClipboardCheck />Review</Link>}
                <Link className="btn sm lab-btn" to={`/scans/${scan.id}`}><FlaskConical />Lab<ArrowRight className="hide-sm" /></Link>
                <CaptureMenu scan={scan} onChanged={onChanged} onDelete={() => setDeleting(scan)} />
              </span>
            </li>
          );
        })}
      </ul>
      {limit && scans.length > limit && (
        <button type="button" className="btn ghost sm capture-more" onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show all ${scans.length} captures`}
        </button>
      )}
      {deleting && (
        <Confirm title="Delete raw capture data" danger confirmLabel="Delete data" onClose={() => setDeleting(null)}
          text={<p>Permanently delete the uploaded photos or video, poses, depth and stored frames of “{captureTitle(deleting)}”? A twin made from it stays.</p>}
          onConfirm={async () => {
            await api.del(`/scans/${deleting.id}`);
            toast.success("Raw data deleted");
            onChanged();
          }} />
      )}
    </>
  );
}
