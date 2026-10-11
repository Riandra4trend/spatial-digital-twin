import {
  ArrowRight, Box, Cctv, ChevronDown, Crosshair, Download, ExternalLink, FlaskConical, HardDrive, Images, Info, Play, Radio, RotateCw, ScanLine, Star, Video, X,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";

import { ApiError } from "../api/client";
import { jobsApi, samplesApi, type SampleInfo } from "../api/samples";
import type { Job } from "../api/types";
import { celebrate } from "../components/celebrate";
import { Chip, ProgressRing, StatusBadge, errorText } from "../components/ui";
import { toast } from "../store/toast";
import { usePageVisible, useJob } from "./jobs";
import { BUSY_SCAN, fmtLicence, fmtSizeMb, isScanSample, phaseBadge, sampleScanInfo, sampleState, toDownloadMb } from "./model";
import { SampleArt, artKindFor } from "./SampleArt";

const KIND: Record<string, { label: string; icon: LucideIcon }> = {
  rgbd_scan: { label: "Depth-camera scan", icon: ScanLine },
  video: { label: "Walkthrough video", icon: Video },
  photos: { label: "Photo set", icon: Images },
  cctv: { label: "CCTV clip", icon: Cctv },
};

type ScanLike = Awaited<ReturnType<typeof samplesApi.scan>>;

/**
 * The scan a loaded sample created, refreshed every 4 s while it is still processing and the tab is visible.
 * `knownStatus` (from the sample list) skips polling for scans that already finished.
 */
function useScanStatus(scanId: string | null, knownStatus: string | null | undefined) {
  const [scan, setScan] = useState<ScanLike | null>(null);
  const visible = usePageVisible();
  const busy = scan ? BUSY_SCAN.has(scan.status) : !knownStatus || BUSY_SCAN.has(knownStatus);
  useEffect(() => {
    if (!scanId) {
      setScan(null);
      return;
    }
    if (!visible || !busy) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = () => {
      samplesApi.scan(scanId)
        .then((s) => alive && setScan(s))
        .catch(() => undefined)
        .finally(() => {
          if (alive) timer = setTimeout(tick, 4000);
        });
    };
    tick();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
    // re-arm only when the scan id, visibility or "still busy" changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scanId, visible, busy]);
  return scan;
}

function loadErrorText(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 404) return "This server cannot load samples yet. Update the backend and try again.";
    if (e.status === 403) return "Only managers and admins can load samples.";
    if (e.status === 409) return "This sample is already loading.";
  }
  return errorText(e);
}

export function SampleCard({ sample, recommended, canLoad, detectorMissing, adminLink, onChanged, index }: {
  sample: SampleInfo;
  recommended: boolean;
  canLoad: boolean;
  /** CCTV samples: the person detector is not installed, so nobody will be detected yet. */
  detectorMissing: boolean;
  /** Link to the Engine room when the viewer may open Admin. */
  adminLink: string | null;
  onChanged: () => void;
  index: number;
}) {
  const [jobId, setJobId] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [credits, setCredits] = useState(false);
  const foot = useRef<HTMLDivElement>(null);
  const watched = jobId ?? (sample.status === "loading" ? sample.job_id : null);
  const scanSample = isScanSample(sample);

  const onFinish = useCallback((j: Job) => {
    if (j.status === "done") {
      const r = foot.current?.getBoundingClientRect();
      const onScreen = r && r.bottom > 0 && r.top < window.innerHeight;
      celebrate(onScreen ? { x: r.left + r.width / 2, y: r.top + 10 } : undefined);
      toast.success(scanSample ? `“${sample.title}” is loaded — watch it turn into a twin in the Lab.` : `“${sample.title}” is loaded — its camera is playing on the space.`);
    } else if (j.status === "cancelled") {
      toast.info(`Stopped loading “${sample.title}”.`);
    } else {
      toast.error(`“${sample.title}” could not be loaded.`);
    }
    onChanged();
  }, [onChanged, sample.title, scanSample]);

  const { job, error: jobError } = useJob(watched, onFinish);
  const st = sampleState(sample, job);
  const scan = useScanStatus(st.phase === "loaded" && scanSample ? st.scanId : null, sample.scan_status);
  const scanInfo = st.phase === "loaded" && scanSample ? sampleScanInfo(sample, scan) : null;
  const downloadMb = toDownloadMb(sample);
  const [badge, badgeLabel] = phaseBadge(st.phase);
  const kind = KIND[sample.kind] ?? { label: sample.kind.replace(/_/g, " "), icon: Play };
  const KindIcon = kind.icon;

  const load = async () => {
    setStarting(true);
    try {
      const r = await samplesApi.load(sample.id);
      setJobId(r.job_id);
    } catch (e) {
      toast.error(loadErrorText(e));
    } finally {
      setStarting(false);
    }
  };

  const cancel = async () => {
    if (!watched) return;
    try {
      await jobsApi.cancel(watched);
      toast.info("Stopping after the current step…");
    } catch (e) {
      toast.error(e);
    }
  };

  const cached = st.phase === "fetched" || downloadMb <= 0;
  const loadLabel = st.phase === "failed" ? "Try again" : cached ? "Load sample" : `Load · ${fmtSizeMb(downloadMb)}`;
  const LoadIcon = st.phase === "failed" ? RotateCw : cached ? Play : Download;

  return (
    <article className={`card sample-card${recommended ? " recommended" : ""}`} style={{ "--i": index } as CSSProperties} aria-labelledby={`sample-${sample.id}`}>
      <div className="sample-art">
        <SampleArt kind={artKindFor(sample.kind)} seed={sample.id} />
        {recommended && <span className="sample-ribbon"><Star />Recommended first</span>}
        <span className="sample-kind"><KindIcon />{kind.label}</span>
      </div>

      <div className="sample-body">
        <h3 id={`sample-${sample.id}`}>{sample.title}</h3>
        <p className="sample-desc">{sample.description}</p>
        <div className="cluster sample-chips">
          <StatusBadge status={badge} label={badgeLabel} />
          <Chip icon={<HardDrive />} title="Download size">{fmtSizeMb(sample.size_mb)}</Chip>
          <button type="button" className={`chip licence-chip${credits ? " open" : ""}`} aria-expanded={credits}
            aria-controls={`credits-${sample.id}`} onClick={() => setCredits((v) => !v)} title="Licence and attribution">
            {fmtLicence(sample.licence)}<ChevronDown className="chev" />
          </button>
        </div>
        {credits && (
          <div className="sample-credits" id={`credits-${sample.id}`}>
            <p>{sample.attribution}</p>
            {sample.source_url && (
              <a href={sample.source_url} target="_blank" rel="noreferrer noopener"><ExternalLink />View the source</a>
            )}
          </div>
        )}
        {sample.space_name && (
          <span className="sample-space"><Box aria-hidden="true" />Loads into the space “{sample.space_name}”</span>
        )}
        {recommended && st.phase !== "loaded" && downloadMb >= 100 && (
          <div className="sample-note"><Info />Heads-up: about a {fmtSizeMb(downloadMb)} download of the full Kinect recording. It takes a few minutes — you can leave this page while it loads.</div>
        )}
        {sample.kind === "cctv" && st.phase === "loaded" && sample.camera_calibrated === false && st.spaceId && (
          <div className="sample-note holo">
            <Crosshair />
            <span>The camera is not calibrated yet, so people are not placed on the plan — <Link to={`/spaces/${st.spaceId}/cameras`}>calibrate it</Link>.</span>
          </div>
        )}
        {sample.kind === "cctv" && detectorMissing && (
          <div className="sample-note holo">
            <Info />
            <span>People are detected once the person detector is installed{adminLink ? <> — <Link to={adminLink}>open the Engine room</Link>.</> : " (ask an admin)."}</span>
          </div>
        )}
      </div>

      <div className="sample-foot" ref={foot}>
        {st.phase === "loading" ? (
          <div className="sample-progress" aria-live="polite">
            <ProgressRing value={st.progress} size={46} tone="holo" />
            <div className="grow">
              <b>Loading…</b>
              <span className="small muted">{jobError ? errorText(jobError) : st.message}</span>
            </div>
            {canLoad && watched && <button type="button" className="btn ghost sm" onClick={cancel}><X />Cancel</button>}
          </div>
        ) : st.phase === "loaded" ? (
          <div className="col sample-done">
            {scanInfo && (
              <div className={`scan-line ${scanInfo.tone}`}>
                {scanInfo.tone === "busy" ? <ProgressRing value={scanInfo.progress} size={22} stroke={3} tone="holo" /> : <span className="dot" />}
                <span>{scanInfo.label}</span>
              </div>
            )}
            <div className="cluster">
              {scanSample && st.scanId && <Link className="btn holo sm" to={`/scans/${st.scanId}`}><FlaskConical />Open Lab</Link>}
              {!scanSample && st.spaceId && <Link className="btn holo sm" to={`/spaces/${st.spaceId}/live`}><Radio />Watch live</Link>}
              {st.spaceId ? <Link className="btn sm" to={`/spaces/${st.spaceId}`}>Open space<ArrowRight /></Link>
                : <Link className="btn sm" to="/">Find it in Spaces<ArrowRight /></Link>}
            </div>
          </div>
        ) : (
          <div className="col sample-idle">
            {st.phase === "failed" && st.error && <div className="error-box small" role="alert">{st.error}</div>}
            {canLoad && (
              <button type="button" className={`btn ${recommended ? "primary" : ""}`} onClick={load} disabled={starting}>
                {starting ? <span className="spin" /> : <LoadIcon />}{loadLabel}
              </button>
            )}
          </div>
        )}
      </div>
    </article>
  );
}
