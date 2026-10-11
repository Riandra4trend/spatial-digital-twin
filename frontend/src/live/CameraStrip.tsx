import { Cctv, ChevronRight, Plus, Users } from "lucide-react";
import { Link } from "react-router-dom";

import type { CameraFull } from "../api/cameras";
import { CameraMedia } from "../cameras/CameraMedia";
import { cameraPhase } from "../cameras/model";
import { EmptyState, Section, Skeleton } from "../components/ui";
import { plural } from "../lib/format";

/** Small live previews of the space's cameras (managers), a link card (other roles) or the "connect a camera" CTA. */
export function CameraStrip({ spaceId, cameras, canManage }: { spaceId: string; cameras: CameraFull[] | null | undefined; canManage: boolean }) {
  const to = `/spaces/${spaceId}/cameras`;
  if (cameras === undefined) return null; // the list could not be loaded: nothing useful to show
  if (!cameras) {
    return (
      <Section title="Cameras">
        <div className="live-cams"><Skeleton height={86} radius={14} /><Skeleton height={86} radius={14} /></div>
      </Section>
    );
  }
  const live = cameras.filter((c) => c.stream?.state === "running").length;
  if (!cameras.length) {
    return (
      <div className="card live-nocams">
        <EmptyState art="live" title="Connect a camera"
          actions={canManage ? <Link className="btn primary" to={to}><Plus />Connect a camera</Link> : <Link className="btn" to={to}>See cameras</Link>}>
          People appear here once a camera watches the room: CCTV, a video file or just a phone.
        </EmptyState>
      </div>
    );
  }
  if (!canManage) {
    return (
      <Link className="card interactive live-camlink" to={to}>
        <span className="live-camlink-icon"><Cctv /></span>
        <span className="live-camlink-text">
          <b>{plural(cameras.length, "camera")}</b>
          <span className="small muted">{live ? `${live} live now` : "None streaming right now"} · see where they look</span>
        </span>
        <ChevronRight />
      </Link>
    );
  }
  return (
    <Section title="Cameras" subtitle={live ? `${live} of ${cameras.length} live` : "None streaming right now"}
      actions={<Link className="btn sm ghost" to={to}>Manage<ChevronRight /></Link>}>
      <div className="live-cams">
        {cameras.slice(0, 6).map((c) => {
          const phase = cameraPhase(c);
          return (
            <Link key={c.id} to={`${to}#cam-${c.id}`} className="live-cam" title={`${c.name} · ${phase.label}`}>
              <div className="live-cam-media"><CameraMedia camera={c} canManage mode="snapshot" /></div>
              <div className="live-cam-meta">
                <span className={`live-dot ${phase.phase}`} aria-hidden="true" />
                <span className="truncate">{c.name}</span>
                {phase.phase === "live" && <span className="live-cam-people mono"><Users />{c.stream?.people ?? 0}</span>}
              </div>
            </Link>
          );
        })}
      </div>
    </Section>
  );
}
