import { Clock, Film, HardDrive, Monitor, RotateCcw, TriangleAlert, Upload } from "lucide-react";
import { useState } from "react";

import { uploadVideo, videoUploadName } from "../api/client";
import type { CaptureHints } from "../api/types";
import { Chip } from "../components/ui";
import { fmtBytes } from "../lib/format";
import { EMPTY_HINTS, parseHints } from "./hints";
import { AdvancedHints, ConsentCheck, UploadStatus } from "./parts";
import { fmtClock, MIN_RECORD_S } from "./recording";
import { useObjectUrl } from "./useObjectUrl";
import { LeaveUploadGuard, uploadLocked, type UploadFlow } from "./useUploadFlow";

/** Server limits for plain videos (services/uploads.py probe_video). */
const MAX_VIDEO_S = 20 * 60;
const MIN_SHORT_SIDE = 360;

export interface VideoMeta { duration: number | null; width: number; height: number }

/** Why the API would refuse this video, or null (unknown values are not judged). */
export function videoProblem(meta: VideoMeta | null, size: number): string | null {
  if (size > 4 * 1024 ** 3) return "This video is larger than 4 GB. Trim it or record a shorter walkthrough.";
  if (!meta) return null;
  if (meta.duration !== null && Number.isFinite(meta.duration) && meta.duration > 0) {
    if (meta.duration < MIN_RECORD_S) return `This video is only ${meta.duration.toFixed(1)} s. Record at least ${MIN_RECORD_S} s (20 s or more works best).`;
    if (meta.duration > MAX_VIDEO_S) return "This video is longer than 20 minutes. Trim it to the walkthrough part.";
  }
  if (meta.width && meta.height && Math.min(meta.width, meta.height) < MIN_SHORT_SIDE) {
    return `The resolution (${meta.width}×${meta.height}) is too low; at least 640×360 is needed.`;
  }
  return null;
}

/**
 * Preview, facts and upload of one plain video (picked or recorded). `knownDuration` overrides the player's value
 * (browser recordings often report no duration until fully played).
 */
export function VideoUploadForm({ spaceId, video, source, flow, knownDuration, onReplace, replaceLabel = "Choose another" }: {
  spaceId: string; video: Blob; source: NonNullable<CaptureHints["source"]>; flow: UploadFlow;
  knownDuration?: number; onReplace: () => void; replaceLabel?: string;
}) {
  const url = useObjectUrl(video);
  const [meta, setMeta] = useState<VideoMeta | null>(null);
  const [consent, setConsent] = useState(false);
  const [hintInput, setHintInput] = useState(EMPTY_HINTS);
  const { hints, errors } = parseHints(hintInput, source);
  const duration = knownDuration ?? meta?.duration ?? null;
  const problem = videoProblem(meta ? { ...meta, duration } : knownDuration ? { duration, width: 0, height: 0 } : null, video.size);
  const name = videoUploadName(video);
  const locked = uploadLocked(flow);
  const ready = !!name && !problem && !Object.keys(errors).length;
  const upload = () => flow.start(({ signal, onProgress }) => uploadVideo(spaceId, video, { captureHints: hints, signal, onProgress }));
  return (
    <div className="video-form">
      <div className="video-preview viz">
        <video src={url ?? undefined} controls playsInline preload="metadata"
          onLoadedMetadata={(e) => {
            const v = e.currentTarget;
            setMeta({ duration: Number.isFinite(v.duration) ? v.duration : null, width: v.videoWidth, height: v.videoHeight });
          }} />
      </div>
      <div className="stack">
        <div className="cluster">
          <Chip icon={<Clock />}>{duration ? fmtClock(duration) : "–:––"}</Chip>
          {meta?.width ? <Chip icon={<Monitor />}>{meta.width}×{meta.height}</Chip> : null}
          <Chip icon={<HardDrive />}>{fmtBytes(video.size)}</Chip>
          <Chip icon={<Film />}>{name ? name.split(".")[1].toUpperCase() : "?"}</Chip>
          {!locked && <button type="button" className="btn ghost sm" onClick={onReplace}><RotateCcw />{replaceLabel}</button>}
        </div>
        {problem && <div className="error-box row"><TriangleAlert className="box-icon" aria-hidden="true" /><span>{problem}</span></div>}
        {!name && <div className="error-box">Use an MP4, MOV or WebM video.</div>}
        <AdvancedHints value={hintInput} onChange={setHintInput} errors={errors} disabled={locked} />
        {flow.state.phase === "idle" ? (
          <div className="cap-submit">
            <ConsentCheck checked={consent} onChange={setConsent} />
            <button type="button" className="btn primary lg" disabled={!ready || !consent} onClick={upload}><Upload />Upload video</button>
          </div>
        ) : (
          <UploadStatus state={flow.state} anchor={flow.anchor} noun={{ one: "your video", many: "videos" }} onPause={flow.pause} onResume={upload} />
        )}
      </div>
      <LeaveUploadGuard blocker={flow.blocker} />
    </div>
  );
}
