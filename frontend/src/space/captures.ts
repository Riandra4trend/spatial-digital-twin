import type { Scan } from "../api/types";
import { fmtClock } from "../capture/recording";
import type { Tone } from "../components/ui";

/** Friendly titles of the pipeline stages (the Pipeline Lab's fixed stage list, plus queue and stitching). */
export const STAGE_TITLE: Record<string, string> = {
  queued: "Waiting in the queue",
  ingest: "Reading your capture",
  keyframes: "Picking the sharpest frames",
  masking: "Hiding people & faces",
  reconstruction: "Finding camera positions & depth",
  fusion: "Building the 3D point cloud",
  scale: "Finding the floor & real-world scale",
  structure: "Tracing walls, doors & windows",
  objects: "Spotting furniture",
  assets: "Packaging the 3D twin",
  review: "Quality check",
  stitch: "Stitching into the twin",
};

export const KIND_LABEL: Record<string, string> = { photo_set: "Photos", video_upload: "Video", phone_capture: "Phone app" };

/** "38 photos", "Walkthrough video · 0:48", "AR capture · LiDAR". */
export function captureTitle(scan: Pick<Scan, "kind" | "quality">): string {
  const q = scan.quality || {};
  if (scan.kind === "photo_set") {
    const n = Array.isArray(q.photos) ? q.photos.length : 0;
    return n ? `${n} ${n === 1 ? "photo" : "photos"}` : "Photo set";
  }
  const seconds = Number(q.video?.duration_s);
  const length = Number.isFinite(seconds) && seconds > 0 ? ` · ${fmtClock(seconds)}` : "";
  if (scan.kind === "phone_capture") return `AR capture${q.depth ? " · LiDAR" : length}`;
  if (scan.kind === "video_upload") return `Walkthrough video${length}`;
  return "Capture";
}

export interface CaptureState {
  /** chip text */
  label: string;
  tone: Tone | "info";
  /** shows a progress ring (processing) */
  busy: boolean;
  /** one line under the title: the current step, the error, or the verdict headline */
  detail: string | null;
}

/** What a capture's status chip and detail line say, from the Lab verdict first, then the scan status. */
export function captureState(scan: Pick<Scan, "status" | "stage" | "error" | "lab_verdict" | "data_deleted_at">): CaptureState {
  const v = scan.lab_verdict;
  if (v && !["queued", "processing", "cancelling"].includes(scan.status)) {
    const score = Number.isFinite(v.score) && v.level !== "failed" ? ` · ${Math.round(v.score)}` : "";
    if (v.level === "works") return { label: `Works${score}`, tone: "ok", busy: false, detail: v.headline };
    if (v.level === "partial") return { label: `Partly works${score}`, tone: "warn", busy: false, detail: v.headline };
    return { label: "Didn't work", tone: "err", busy: false, detail: v.headline || scan.error };
  }
  switch (scan.status) {
    case "uploading": return { label: "Upload unfinished", tone: "default", busy: false, detail: "Pick the same files on the Capture page to continue" };
    case "queued": return { label: "Queued", tone: "info", busy: true, detail: STAGE_TITLE.queued };
    case "processing": return { label: "Processing", tone: "info", busy: true, detail: (scan.stage && STAGE_TITLE[scan.stage]) || "Processing" };
    case "cancelling": return { label: "Stopping", tone: "default", busy: true, detail: "Stopping after the current step" };
    case "review": return { label: "Ready for review", tone: "warn", busy: false, detail: "Confirm the furniture and sizes, then publish" };
    case "done": return { label: "Done", tone: "ok", busy: false, detail: null };
    case "failed": return { label: "Didn't work", tone: "err", busy: false, detail: scan.error };
    case "cancelled": return { label: "Cancelled", tone: "default", busy: false, detail: scan.data_deleted_at ? "Raw data deleted" : null };
    default: return { label: scan.status.replace(/_/g, " "), tone: "default", busy: false, detail: null };
  }
}

/** Scans whose processing is still moving (the page polls while any exist). */
export const isActiveScan = (scan: Pick<Scan, "status">) => ["queued", "processing", "cancelling"].includes(scan.status);
