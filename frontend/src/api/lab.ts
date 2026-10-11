// Pipeline Lab: GET /scans/{id}/lab (SPEC.md §3 B.3) and the payloads of its artifacts.
// Mirrors backend/app/pipeline/lab.py (`lab_response`, `LabRecorder`, `record_*`). Plan coordinates: metres, z up.
import { api, ApiError } from "./client";
import type { Scan, Vec2, Vec3 } from "./types";

/** The ten stages, in pipeline order. */
export const LAB_STAGE_NAMES = [
  "ingest", "keyframes", "masking", "reconstruction", "fusion", "scale", "structure", "objects", "assets", "review",
] as const;
export type LabStageName = (typeof LAB_STAGE_NAMES)[number];

export type LabStageStatus = "pending" | "running" | "done" | "failed" | "skipped";
/** How well a stage went (null: no opinion, e.g. while it runs). */
export type LabStageVerdict = "good" | "ok" | "weak" | "fail";
export type LabArtifactKind = "image" | "points" | "trajectory" | "chart" | "plan" | "json";

export interface LabArtifact {
  kind: LabArtifactKind;
  /** Storage key, e.g. "scans/{id}/lab/fusion/cloud.ply"; stable within a run (an artifact may be rewritten). */
  key: string;
  label: string;
  width: number | null;
  height: number | null;
  /** Points in a cloud, cameras in a trajectory, rows of a JSON list. */
  count: number | null;
  /** Signed, relative (or presigned absolute) download URL; added by the API, absent in the stored index. */
  url?: string;
  /** Extras some recorders add: the coordinate frame of points ("upright" before scale, "plan" after). */
  frame?: "plan" | "upright";
  up?: "z";
  /** Top-down images: metres per pixel, plan coordinates of the top-left pixel, and +y pointing up. */
  m_per_px?: number;
  origin?: Vec2;
  flip_y?: boolean;
}

export interface LabStage {
  name: LabStageName | string;
  title: string;
  status: LabStageStatus;
  started_at: string | null;
  duration_s: number | null;
  /** One line, e.g. "38 of 412 frames kept". */
  summary: string | null;
  metrics: Record<string, unknown>;
  verdict: LabStageVerdict | null;
  notes: string[];
  artifacts: LabArtifact[];
}

export type LabVerdictLevel = "works" | "partial" | "failed";

export interface LabVerdict {
  level: LabVerdictLevel;
  headline: string;
  reasons: string[];
  next_steps: string[];
  /** 0-100 (0 for failed runs). */
  score: number;
}

export interface LabJob {
  id?: string;
  status: string;
  progress: number;
  stage: string | null;
  message: string | null;
}

export interface LabPhotoProbe { name: string; width?: number; height?: number; f35?: number | null }
export interface LabVideoProbe { width?: number; height?: number; fps?: number; frames?: number; duration_s?: number }
export interface LabCaptureHints { hfov_deg?: number; camera_height_m?: number; source?: "upload" | "browser" | "sample" | string }
/** Real sample data attribution (B4 writes it into space.settings["sample"]); shape kept loose on purpose. */
export interface LabSampleInfo {
  id?: string;
  title?: string;
  licence?: string;
  license?: string;
  attribution?: string;
  source_url?: string;
  [k: string]: unknown;
}

export interface LabInput {
  kind: string;
  files: { name: string; size: number | null }[];
  bytes?: number;
  photos?: LabPhotoProbe[];
  video?: LabVideoProbe;
  device?: Record<string, unknown> | string;
  capture_hints?: LabCaptureHints;
  sample?: LabSampleInfo | string;
}

export interface LabCapabilities {
  sfm_cpu: boolean;
  mono_depth: boolean;
  /** Person detector name ("yolox-s", "rf-detr-seg"…), null when none is installed. */
  person_detector: string | null;
  face_blur: boolean;
}

/** `scan.quality.ground_truth` for real samples with motion-capture ground truth (TUM). */
export interface LabGroundTruth { ate_rmse_m?: number; ate_median_m?: number; scale_error_pct?: number; frames?: number }

export type LabScan = Scan & { lab_verdict?: { level: LabVerdictLevel; headline: string; score: number } | null };

export interface LabResponse {
  scan: LabScan;
  job: LabJob | null;
  input: LabInput;
  /** Job id of the run (changes on retry). */
  run_id?: string | null;
  started_at?: string | null;
  /** Always the ten stages in order; stages the run has not reached are "pending". */
  stages: LabStage[];
  verdict: LabVerdict | null;
  twin_id: string | null;
  capabilities: LabCapabilities;
}

// ------------------------------------------------------------------------------------------- artifact payloads
export interface TrajectoryCamera {
  /** Camera centre. */
  p: Vec3;
  /** Viewing direction (unit). */
  d: Vec3;
  /** Photo position or video frame number. */
  i?: number;
  /** Seconds into the video. */
  t?: number;
}

export interface TrajectoryData {
  cameras: TrajectoryCamera[];
  method?: string;
  /** "upright" (levelled, before the floor is found) or "plan" (metres, floor at z = 0). */
  frame?: "plan" | "upright";
  up?: "z";
  units?: "m" | "relative";
}

export interface HistogramChartData {
  type: "histogram";
  bin_m: number;
  values: number[];
  /** Height of the lower edge of the first bin. */
  origin_m: number;
  marks: { floor?: number | null; ceiling?: number | null };
  unit?: string;
  x_label?: string;
  y_label?: string;
}

export interface PlanWall { id?: string; a: Vec2; b: Vec2; thickness?: number; height?: number; kind?: string; confidence?: number | null }
export interface PlanOpening {
  id?: string; wall_id?: string; kind: "door" | "window" | "opening" | string; offset?: number; width: number;
  height?: number; sill?: number; a?: Vec2 | null; b?: Vec2 | null;
}

export interface PlanData {
  outline: Vec2[];
  walls: PlanWall[];
  openings: PlanOpening[];
  columns?: { id?: string; center: Vec2 }[];
  ceiling_height?: number | null;
  ceiling_measured?: boolean;
  outline_from?: string | null;
  /** Camera positions (plan xy). */
  cameras?: Vec2[];
}

/** One row of objects/objects.json. */
export interface LabObject {
  key: string; category: string; label?: string | null; center: Vec2; elevation?: number; size: Vec3; rotation?: number;
  confidence?: number; size_confidence?: number; source?: string;
}

/** scale/facts.json */
export interface ScaleFacts {
  scale_source?: string; factor?: number; prescale?: number | null; camera_height_target_m?: number | null;
  median_camera_height_m?: number | null; ceiling_height_m?: number | null; up?: string | null; yaw_deg?: number | null;
  manhattan_strength?: number | null;
}

// ------------------------------------------------------------------------------------------- calls
export function fetchLab(scanId: string, signal?: AbortSignal): Promise<LabResponse> {
  return api.get<LabResponse>(`/scans/${encodeURIComponent(scanId)}/lab`, undefined, signal);
}

/** True for FastAPI's own 404 (no such route): the server predates the Pipeline Lab. A missing scan says "scan not found". */
export function isMissingRoute(e: unknown): boolean {
  return e instanceof ApiError && e.status === 404 && /^not found$/i.test(e.message.trim());
}

export async function fetchScan(scanId: string, signal?: AbortSignal): Promise<Scan> {
  return api.get<Scan>(`/scans/${encodeURIComponent(scanId)}`, undefined, signal);
}

export const retryScan = (scanId: string) => api.post<Scan>(`/scans/${encodeURIComponent(scanId)}/retry`);
export const cancelScan = (scanId: string) => api.post<Scan>(`/scans/${encodeURIComponent(scanId)}/cancel`);

/**
 * Downloads an artifact file. Signed URLs need no auth header. `cache: "no-cache"` revalidates with the server:
 * the backend rewrites some artifacts under the same key within a run (camera path and cloud re-expressed in the
 * plan frame) while their signed URL stays identical for an hour.
 */
export async function fetchArtifact(url: string, signal?: AbortSignal): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(url, { signal, cache: url.startsWith("data:") || url.startsWith("blob:") ? "default" : "no-cache" });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "Cannot reach the server to load this preview.");
  }
  if (!res.ok) {
    throw new ApiError(res.status, res.status === 403 ? "This preview link expired; it refreshes on the next update."
      : res.status === 404 ? "This preview is no longer available." : `Could not load the preview (${res.status}).`);
  }
  return res;
}

export async function fetchArtifactJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const res = await fetchArtifact(url, signal);
  return (await res.json()) as T;
}
