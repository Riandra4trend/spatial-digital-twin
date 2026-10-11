// Pure helpers behind the Pipeline Lab page (no React, no DOM): stage copy, progress, polling cadence, metric
// chips, verdict wording, the downloadable report and artifact URLs. Covered by model.test.ts.
import {
  LAB_STAGE_NAMES, type LabArtifact, type LabGroundTruth, type LabInput, type LabResponse, type LabStage,
  type LabStageName, type LabStageStatus, type LabStageVerdict, type LabVerdict, type LabVerdictLevel,
} from "../api/lab";
import type { Scan } from "../api/types";
import { fmtDuration, fmtInt, fmtNum, fmtPct, parseApiDate, plural } from "../lib/format";

export type Tone = "ok" | "warn" | "err" | "info" | "holo" | "default";

export interface StageInfo {
  title: string;
  /** Two or three words, for tight lists ("Point cloud"). */
  short: string;
  /** One plain-language sentence: what happens in this stage. */
  what: string;
  /** Share of the job's overall progress this stage covers (backend/app/pipeline/run.py). */
  range: [number, number];
}

export const STAGE_INFO: Record<LabStageName, StageInfo> = {
  ingest: { short: "Reading", title: "Reading your capture", range: [0, 0.04],
    what: "We open your photos or video, check their size and quality, and read the camera details." },
  keyframes: { short: "Sharpest frames", title: "Picking the sharpest frames", range: [0.04, 0.16],
    what: "Blurry, dark and near-duplicate views are skipped; the sharpest views of the room are kept." },
  masking: { short: "People & faces", title: "Hiding people & faces", range: [0.16, 0.24],
    what: "People are found and masked so they never end up in the model, and faces are blurred in every preview." },
  reconstruction: { short: "Camera positions", title: "Finding camera positions & depth", range: [0.24, 0.55],
    what: "Matching details between views tells us where the camera stood for each one and how far away things are." },
  fusion: { short: "Point cloud", title: "Building the 3D point cloud", range: [0.55, 0.64],
    what: "Every depth view is merged into one cloud of coloured 3D points." },
  scale: { short: "Floor & scale", title: "Finding the floor & real-world scale", range: [0.64, 0.68],
    what: "We find the floor and the ceiling, level the room and work out its real size in metres." },
  structure: { short: "Walls & openings", title: "Tracing walls, doors & windows", range: [0.68, 0.78],
    what: "Walls are traced from the points, and doors and windows show up as gaps in them." },
  objects: { short: "Furniture", title: "Spotting furniture", range: [0.78, 0.86],
    what: "Furniture-shaped clusters of points become tables, chairs, shelves and more." },
  assets: { short: "Packaging", title: "Packaging the 3D twin", range: [0.86, 0.97],
    what: "The point cloud, mesh and preview splats you will explore in 3D are written out." },
  review: { short: "Quality check", title: "Quality check", range: [0.97, 1],
    what: "The result is scored and checked, so you know how far to trust it." },
};

export function stageInfo(name: string): StageInfo | null {
  return (STAGE_INFO as Record<string, StageInfo>)[name] ?? null;
}

const clamp01 = (v: number) => (Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

// ------------------------------------------------------------------------------------------- run state
/** Scan statuses during which the Lab keeps polling. */
export const ACTIVE_STATUSES = new Set(["uploading", "queued", "processing", "cancelling"]);

export function isActive(lab: Pick<LabResponse, "scan"> | null | undefined): boolean {
  return !!lab && ACTIVE_STATUSES.has(lab.scan.status);
}

/** Next poll delay: 1.5 s while processing, 5 s after two minutes of watching (or while an upload finishes). */
export function pollDelay(status: string | null | undefined, watchedMs: number): number | null {
  if (!status || !ACTIVE_STATUSES.has(status)) return null;
  if (status === "uploading") return 5000;
  return watchedMs < 120_000 ? 1500 : 5000;
}

/** The stage that is running now (or, from the job, the one about to run). */
export function currentStage(lab: LabResponse): LabStage | null {
  const running = lab.stages.find((s) => s.status === "running");
  if (running) return running;
  if (!isActive(lab)) return null;
  const name = lab.job?.stage ?? lab.scan.stage;
  return lab.stages.find((s) => s.name === name && s.status === "pending") ?? null;
}

/** Overall progress 0-1 (1 once the run has finished). */
export function overallProgress(lab: LabResponse): number {
  if (!isActive(lab) && (lab.verdict || lab.scan.status === "review")) return 1;
  const p = num(lab.job?.progress) ?? num(lab.scan.progress) ?? 0;
  return clamp01(p);
}

/** Progress inside one stage, from the overall progress and the stage's share of it. */
export function stageProgress(name: string, overall: number): number {
  const info = stageInfo(name);
  if (!info) return 0;
  const [lo, hi] = info.range;
  return clamp01((overall - lo) / Math.max(1e-6, hi - lo));
}

export function settledCount(stages: LabStage[]): number {
  return stages.filter((s) => s.status === "done" || s.status === "failed" || s.status === "skipped").length;
}

/**
 * A key that changes whenever the run moves on: JSON artifacts are re-fetched (revalidated) when it changes,
 * because the backend rewrites the camera path in the plan frame later in the same run.
 */
export function labRevision(lab: LabResponse): string {
  return `${lab.run_id ?? lab.started_at ?? ""}:${settledCount(lab.stages)}:${lab.verdict?.level ?? ""}`;
}

/** Stage cards open by default: running and failed ones, and finished ones with something to show. */
export function defaultExpanded(s: LabStage): boolean {
  if (s.status === "running" || s.status === "failed") return true;
  if (s.status === "done" || s.status === "skipped") return s.artifacts.length > 0 || s.notes.length > 0;
  return false;
}

/** Seconds the run took (or has been running). */
export function runSeconds(lab: LabResponse, now = Date.now()): number | null {
  const start = parseApiDate(lab.started_at ?? lab.stages.find((s) => s.started_at)?.started_at ?? null);
  if (!start) return null;
  if (isActive(lab)) return Math.max(0, (now - start.getTime()) / 1000);
  const end = parseApiDate(lab.scan.completed_at);
  if (end && end.getTime() >= start.getTime()) return (end.getTime() - start.getTime()) / 1000;
  const total = lab.stages.reduce((t, s) => t + (num(s.duration_s) ?? 0), 0);
  return total > 0 ? total : null;
}

/** Seconds a running stage has been going. */
export function stageElapsed(s: LabStage, now = Date.now()): number | null {
  if (s.status !== "running") return num(s.duration_s);
  const start = parseApiDate(s.started_at);
  return start ? Math.max(0, (now - start.getTime()) / 1000) : null;
}

export interface TimeShare { name: string; title: string; short: string; seconds: number; share: number; status: LabStageStatus }

/** Where the time went: finished (and running) stages with their share of the total. */
export function timeBreakdown(lab: LabResponse, now = Date.now()): TimeShare[] {
  const rows = lab.stages
    .map((s) => {
      const info = stageInfo(s.name);
      const title = s.title || info?.title || s.name;
      return { name: s.name, title, short: info?.short ?? title, status: s.status, seconds: stageElapsed(s, now) ?? 0 };
    })
    .filter((r) => r.seconds > 0);
  const total = rows.reduce((t, r) => t + r.seconds, 0);
  return rows.map((r) => ({ ...r, share: total > 0 ? r.seconds / total : 0 }));
}

// ------------------------------------------------------------------------------------------- wording
export function verdictTone(level: LabVerdictLevel | null | undefined): Tone {
  return level === "works" ? "ok" : level === "partial" ? "warn" : level === "failed" ? "err" : "default";
}

export const STAGE_VERDICT: Record<LabStageVerdict, { label: string; tone: Tone }> = {
  good: { label: "Good", tone: "ok" },
  ok: { label: "OK", tone: "info" },
  weak: { label: "Weak", tone: "warn" },
  fail: { label: "Failed", tone: "err" },
};

export const STAGE_STATUS_LABEL: Record<LabStageStatus, string> = {
  pending: "Waiting", running: "Running", done: "Done", failed: "Failed", skipped: "Skipped",
};

export const METHOD_LABEL: Record<string, string> = {
  lidar: "LiDAR + device tracking", stereo: "Device tracking + stereo", mapanything: "MapAnything (GPU)",
  colmap: "COLMAP", sfm_cpu: "SfM (OpenCV)", mono: "Single-photo depth",
};

export const SCALE_LABEL: Record<string, string> = {
  lidar: "depth sensor", device_poses: "phone tracking", aruco: "ArUco marker", reference_distance: "tape measure",
  model: "depth model", prior: "camera height", unknown: "unknown", manual: "manual measurement", floorplan: "floor plan",
};

const DETECTOR_LABEL: Record<string, string> = {
  "yolox-s": "YOLOX", "yolox-tiny": "YOLOX-tiny", "rf-detr-seg": "RF-DETR", rfdetr: "RF-DETR",
};

export function detectorLabel(name: string | null | undefined): string | null {
  if (!name) return null;
  return DETECTOR_LABEL[name.toLowerCase()] ?? name;
}

function humanize(key: string): string {
  const s = key.replace(/_/g, " ").replace(/\s+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** "0:48", "1:05:09". */
export function clock(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "–";
  const t = Math.round(seconds);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = String(t % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

const meters = (v: number) => `${fmtNum(v, 2)} m`;

/** File sizes in decimal units, like the backend's stage summaries ("5.2 MB" = 5.2 × 10⁶ bytes). */
export function fmtSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return "–";
  if (bytes < 1000) return `${Math.round(bytes)} B`;
  if (bytes < 1e6) return `${Math.round(bytes / 1e3)} kB`;
  if (bytes < 1e9) return `${fmtNum(bytes / 1e6, 1)} MB`;
  return `${fmtNum(bytes / 1e9, 2)} GB`;
}
const yesNo = (v: unknown) => (v === true ? "yes" : v === false ? "no" : null);

export interface MetricChip { key: string; label: string; value: string }

type Fmt = (v: unknown, m: Record<string, unknown>) => string | null;
interface MetricDef { key: string; label: string; fmt?: Fmt; hide?: (m: Record<string, unknown>) => boolean }

const int: Fmt = (v) => (num(v) === null ? null : fmtInt(v as number));
const str: Fmt = (v) => (typeof v === "string" && v ? v.replace(/_/g, " ") : num(v) !== null ? String(v) : null);

/** The metrics worth a chip, per stage, with labels and units (others fall back to a humanised key). */
const METRICS: Record<LabStageName, MetricDef[]> = {
  ingest: [
    { key: "photos", label: "Photos", fmt: int },
    { key: "megapixels", label: "Size", fmt: (v) => (num(v) === null ? null : `${fmtNum(v as number, 1)} MP`) },
    { key: "with_focal", label: "With focal length", fmt: (v, m) => (num(v) === null ? null : num(m.photos) !== null ? `${v} of ${m.photos}` : String(v)) },
    { key: "width", label: "Resolution", fmt: (v, m) => (num(v) !== null && num(m.height) !== null ? `${v}×${m.height}` : null) },
    { key: "duration_s", label: "Length", fmt: (v) => (num(v) === null ? null : clock(v as number)) },
    { key: "fps", label: "Frame rate", fmt: (v) => (num(v) === null ? null : `${fmtNum(v as number, 0)} fps`) },
    { key: "frames", label: "Frames", fmt: int },
    { key: "poses", label: "Device poses", fmt: yesNo },
    { key: "depth", label: "Depth sensor", fmt: yesNo },
  ],
  keyframes: [
    { key: "kept", label: "Kept", fmt: int },
    { key: "analysed", label: "Looked at", fmt: int },
    { key: "blurry_rejected", label: "Blurry, skipped", fmt: int },
    { key: "dark", label: "Too dark", fmt: (v) => (num(v) ? fmtInt(v as number) : null) },
    { key: "median_sharpness", label: "Median sharpness", fmt: (v) => (num(v) === null ? null : fmtInt(v as number)) },
  ],
  masking: [
    { key: "frames_with_people", label: "With people", fmt: (v, m) => (num(v) === null ? null : num(m.frames) !== null ? `${v} of ${m.frames}` : String(v)) },
    { key: "detector", label: "Person detector", fmt: (v) => detectorLabel(typeof v === "string" ? v : null) ?? "none" },
    { key: "face_blur", label: "Face blur", fmt: (v) => (v === true ? "on" : v === false ? "off" : null) },
  ],
  reconstruction: [
    { key: "method", label: "Method", fmt: (v) => (typeof v === "string" ? METHOD_LABEL[v] ?? v : null) },
    { key: "registered", label: "Cameras placed", fmt: (v, m) => (num(v) === null ? null : num(m.total) !== null ? `${v} of ${m.total}` : String(v)) },
    { key: "views", label: "Cameras", fmt: int, hide: (m) => num(m.registered) !== null },
    { key: "reproj_rms_px", label: "Reprojection error", fmt: (v) => (num(v) === null ? null : `${fmtNum(v as number, 2)} px`) },
    { key: "match_inliers", label: "Matches agreeing", fmt: (v, m) => (num(v) === null ? null : num(m.matches) !== null ? `${fmtInt(v as number)} of ${fmtInt(m.matches as number)}` : fmtInt(v as number)) },
    { key: "pairs_verified", label: "Image pairs verified", fmt: int },
    { key: "focal_px", label: "Focal length", fmt: (v) => (num(v) === null ? null : `${fmtInt(v as number)} px`) },
    { key: "sparse_points", label: "Sparse points", fmt: (v) => (num(v) ? fmtInt(v as number) : null) },
    { key: "points", label: "Points", fmt: int, hide: (m) => num(m.sparse_points) !== null },
    { key: "prescale", label: "Pre-scale", fmt: (v) => (num(v) === null ? null : `×${fmtNum(v as number, 3)}`) },
    { key: "dense", label: "Depth", fmt: (v) => (v === true ? "dense" : v === false ? "sparse" : null) },
    { key: "method_detail", label: "Detail", fmt: str },
  ],
  fusion: [
    { key: "points", label: "Points", fmt: int },
    { key: "analysis_points", label: "Analysis points", fmt: (v) => (num(v) ? fmtInt(v as number) : null) },
  ],
  scale: [
    { key: "source", label: "Scale from", fmt: (v) => (typeof v === "string" ? SCALE_LABEL[v] ?? v.replace(/_/g, " ") : null) },
    { key: "factor", label: "Factor", fmt: (v) => (num(v) === null ? null : `×${fmtNum(v as number, 3)}`) },
    { key: "camera_height_m", label: "Camera height", fmt: (v) => (num(v) === null ? null : meters(v as number)) },
    { key: "ceiling_m", label: "Ceiling", fmt: (v) => (num(v) === null ? null : meters(v as number)) },
  ],
  structure: [
    { key: "walls", label: "Walls", fmt: int },
    { key: "doors", label: "Doors", fmt: int },
    { key: "windows", label: "Windows", fmt: int },
    { key: "openings", label: "Openings", fmt: (v) => (num(v) ? fmtInt(v as number) : null) },
    { key: "floor_area_m2", label: "Floor area", fmt: (v) => (num(v) === null ? null : `${fmtNum(v as number, 1)} m²`) },
    { key: "ceiling_m", label: "Ceiling", fmt: (v) => (num(v) === null ? null : meters(v as number)) },
    { key: "outline_from", label: "Outline from", fmt: str },
  ],
  objects: [
    { key: "objects", label: "Objects", fmt: int },
    { key: "floor_coverage", label: "Floor seen", fmt: (v) => (num(v) === null ? null : fmtPct(v as number)) },
  ],
  assets: [
    { key: "files", label: "Files", fmt: int },
    { key: "bytes", label: "Total size", fmt: (v) => (num(v) === null ? null : fmtSize(v as number)) },
  ],
  review: [
    { key: "score", label: "Score", fmt: (v) => (num(v) === null ? null : `${fmtInt(v as number)} / 100`) },
    { key: "warnings", label: "Warnings", fmt: (v) => (Array.isArray(v) ? String(v.length) : int(v, {})) },
  ],
};

/** Keys that are already said elsewhere (summary, other chips) or are internal. */
const SKIP = new Set(["world", "metric", "scale_source", "height", "total", "matches", "by_category", "frames", "dense_points"]);

/** Metric chips for a stage: known metrics first (formatted), then any other plain values; at most `max`. */
export function formatMetrics(stage: Pick<LabStage, "name" | "metrics">, max = 8): MetricChip[] {
  const m = stage.metrics || {};
  const defs = (METRICS as Record<string, MetricDef[]>)[stage.name] ?? [];
  const out: MetricChip[] = [];
  const used = new Set<string>();
  for (const d of defs) {
    used.add(d.key);
    if (!(d.key in m) || d.hide?.(m)) continue;
    const value = (d.fmt ?? str)(m[d.key], m);
    if (value !== null && value !== "") out.push({ key: d.key, label: d.label, value });
  }
  for (const [k, v] of Object.entries(m)) {
    if (used.has(k) || SKIP.has(k)) continue;
    let value: string | null = null;
    if (typeof v === "number" && Number.isFinite(v)) value = Number.isInteger(v) ? fmtInt(v) : fmtNum(v, 2);
    else if (typeof v === "string" && v) value = v.replace(/_/g, " ");
    else if (typeof v === "boolean") value = v ? "yes" : "no";
    if (value !== null) out.push({ key: k, label: humanize(k), value });
  }
  return out.slice(0, max);
}

/** Title for the page header from what was captured. */
export function captureTitle(input: LabInput | null | undefined, kind?: string): string {
  const k = input?.kind ?? kind ?? "";
  if (k === "photo_set") {
    const n = input?.photos?.length || input?.files?.filter((f) => /^photo_/i.test(f.name)).length || 0;
    return n ? plural(n, "photo") : "Photo set";
  }
  if (k === "video_upload") {
    const d = num(input?.video?.duration_s);
    return d !== null ? `Walkthrough video · ${clock(d)}` : "Walkthrough video";
  }
  if (k === "phone_capture") {
    const dev = input?.device;
    const lidar = typeof dev === "object" && dev !== null && (dev as Record<string, unknown>).has_lidar === true;
    return lidar ? "AR capture · LiDAR" : "AR capture";
  }
  return k ? humanize(k) : "Capture";
}

/** What was uploaded, in one line ("38 photos · 4032×3024 · 412 MB"). */
export function inputLine(input: LabInput | null | undefined): string | null {
  if (!input) return null;
  const parts: string[] = [];
  if (input.kind === "photo_set") {
    const p = input.photos?.[0];
    if (p?.width && p?.height) parts.push(`${p.width}×${p.height}`);
  } else if (input.video?.width && input.video?.height) {
    parts.push(`${input.video.width}×${input.video.height}`);
    if (num(input.video.fps) !== null) parts.push(`${fmtNum(input.video.fps!, 0)} fps`);
  }
  const bytes = num(input.bytes) ?? input.files.reduce((t, f) => t + (num(f.size) ?? 0), 0);
  if (bytes > 0) parts.push(fmtSize(bytes));
  return parts.length ? parts.join(" · ") : null;
}

/** Sample-data attribution, whichever shape the backend sends. */
export function sampleInfo(input: LabInput | null | undefined): { title: string; licence: string | null; attribution: string | null; url: string | null } | null {
  const s = input?.sample;
  if (!s) return null;
  if (typeof s === "string") return { title: s, licence: null, attribution: null, url: null };
  const text = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : null);
  return {
    title: text(s.title) ?? text(s.id) ?? "Real sample data",
    licence: text(s.licence) ?? text(s.license),
    attribution: text(s.attribution),
    url: text(s.source_url) ?? text(s.url),
  };
}

export interface ReasonLine { text: string; tone: Tone }

/**
 * Verdict reasons with a tone: on a failed run the cause is an error and "Stopped at…" is context; otherwise a
 * reason that is one of the quality warnings (the review stage's notes) is a warning, the rest are achievements.
 * The ground-truth sentence is dropped when it is shown separately.
 */
export function classifyReasons(verdict: LabVerdict, stages: LabStage[], hideGroundTruth = false): ReasonLine[] {
  const warnings = new Set(stages.find((s) => s.name === "review")?.notes ?? []);
  return verdict.reasons
    .filter((r) => r && !(hideGroundTruth && /ground truth/i.test(r)))
    .map((text) => {
      if (verdict.level === "failed") return { text, tone: /^stopped at/i.test(text) ? "info" : "err" };
      if (warnings.has(text) || /partial evidence|unknown scale/i.test(text)) return { text, tone: "warn" };
      return { text, tone: "ok" };
    });
}

function distance(m: number): string {
  return m < 1 ? `${fmtNum(m * 100, 1)} cm` : `${fmtNum(m, 2)} m`;
}

/** The proud line for samples with motion-capture ground truth. */
export function groundTruth(lab: LabResponse): { headline: string; detail: string | null } | null {
  const gt = (lab.scan.quality?.ground_truth ?? null) as LabGroundTruth | null;
  const rmse = num(gt?.ate_rmse_m);
  if (!gt || rmse === null) return null;
  const detail = [
    num(gt.ate_median_m) !== null ? `median ${distance(gt.ate_median_m!)}` : null,
    num(gt.scale_error_pct) !== null ? `scale off by ${fmtNum(Math.abs(gt.scale_error_pct!), 1)} %` : null,
    num(gt.frames) !== null ? plural(gt.frames!, "frame") + " compared" : null,
  ].filter(Boolean).join(" · ");
  return { headline: `Camera path within ${distance(rmse)} of motion-capture ground truth`, detail: detail || null };
}

export interface CapabilityItem { key: string; text: string; tone: Tone }

/** "Running on CPU · SfM (OpenCV) · people blurred by YOLOX + YuNet" as separate items. */
export function capabilityItems(lab: LabResponse): CapabilityItem[] {
  const caps = lab.capabilities;
  const method = lab.stages.find((s) => s.name === "reconstruction")?.metrics?.method;
  const items: CapabilityItem[] = [];
  if (typeof method === "string" && method) {
    items.push({ key: "device", text: method === "mapanything" ? "Running on GPU" : "Running on CPU", tone: "default" });
    items.push({ key: "method", text: METHOD_LABEL[method] ?? method, tone: "holo" });
  } else {
    items.push({ key: "method", text: caps?.sfm_cpu ? "CPU structure-from-motion ready" : "Reconstruction engine", tone: "default" });
  }
  const det = detectorLabel(caps?.person_detector);
  if (det && caps?.face_blur) items.push({ key: "privacy", text: `people blurred by ${det} + YuNet`, tone: "ok" });
  else if (det) items.push({ key: "privacy", text: `people masked by ${det}`, tone: "ok" });
  else if (caps?.face_blur) items.push({ key: "privacy", text: "faces blurred by YuNet", tone: "ok" });
  else items.push({ key: "privacy", text: "no person or face models: previews hidden", tone: "warn" });
  if (caps?.mono_depth) items.push({ key: "mono", text: "single-photo depth ready", tone: "default" });
  return items;
}

// ------------------------------------------------------------------------------------------- artifacts
/**
 * Artifact URL for <img>/fetch. Our own signed URLs are cached by the browser for an hour and stay identical for
 * an hour, while a retry (new run) or a rewrite (cloud re-expressed in the plan frame) reuses the storage key:
 * a version parameter keeps those apart. Absolute (presigned) and data:/blob: URLs are used unchanged.
 */
export function artifactUrl(a: LabArtifact, run: string | null | undefined): string | null {
  const url = a.url;
  if (!url) return null;
  if (!url.startsWith("/")) return url;
  const v = [run ?? "", a.frame ?? "", a.count ?? "", a.width ?? "", a.height ?? ""].join("-").replace(/-+$/, "");
  return v ? `${url}${url.includes("?") ? "&" : "?"}v=${encodeURIComponent(v)}` : url;
}

/** File-name part of a storage key ("scans/x/lab/fusion/cloud.ply" → "cloud"). */
export function artifactName(a: Pick<LabArtifact, "key">): string {
  const base = a.key.split("/").pop() ?? a.key;
  return base.replace(/\.[a-z0-9]+$/i, "");
}

export function findArtifact(stages: LabStage[], stage: string, kind: LabArtifact["kind"], name?: string): LabArtifact | null {
  const s = stages.find((x) => x.name === stage);
  return s?.artifacts.find((a) => a.kind === kind && (!name || artifactName(a) === name) && !!a.url) ?? null;
}

// ------------------------------------------------------------------------------------------- report
/** The downloadable report: everything the page shows, without the (expiring) signed URLs. */
export function buildReport(lab: LabResponse, generatedAt = new Date()) {
  const q = lab.scan.quality || {};
  return {
    report: "Pipeline Lab",
    generated_at: generatedAt.toISOString(),
    scan: {
      id: lab.scan.id, space_id: lab.scan.space_id, kind: lab.scan.kind, status: lab.scan.status,
      created_at: lab.scan.created_at, completed_at: lab.scan.completed_at, twin_id: lab.twin_id,
    },
    run: { id: lab.run_id ?? null, started_at: lab.started_at ?? null, seconds: runSeconds(lab, generatedAt.getTime()) },
    input: lab.input,
    verdict: lab.verdict,
    ground_truth: q.ground_truth ?? null,
    quality: { score: q.score ?? null, warnings: Array.isArray(q.warnings) ? q.warnings : [] },
    capabilities: lab.capabilities,
    stages: lab.stages.map((s) => ({
      name: s.name, title: s.title, status: s.status, started_at: s.started_at, duration_s: s.duration_s,
      summary: s.summary, verdict: s.verdict, metrics: s.metrics, notes: s.notes,
      artifacts: s.artifacts.map(({ kind, key, label, width, height, count }) => ({ kind, key, label, width, height, count })),
    })),
  };
}

export function reportFileName(lab: LabResponse): string {
  return `pipeline-lab-${lab.scan.id}.json`;
}

// ------------------------------------------------------------------------------------------- fallback
function pendingStage(name: LabStageName): LabStage {
  return { name, title: STAGE_INFO[name].title, status: "pending", started_at: null, duration_s: null, summary: null,
    metrics: {}, verdict: null, notes: [], artifacts: [] };
}

/**
 * A Lab view built from the scan alone, for servers without GET /scans/{id}/lab: stages before the scan's current
 * one are done, the current one runs (or failed), the rest wait (or were skipped).
 */
export function labFromScan(scan: Scan): LabResponse {
  const at = (LAB_STAGE_NAMES as readonly string[]).indexOf(scan.stage ?? "");
  const active = ACTIVE_STATUSES.has(scan.status);
  const finished = scan.status === "review";
  const stopped = scan.status === "failed" || scan.status === "cancelled";
  const stages = LAB_STAGE_NAMES.map((name, i): LabStage => {
    let status: LabStageStatus = "pending";
    if (finished) status = "done";
    else if (at >= 0 && i < at) status = "done";
    else if (at >= 0 && i === at) status = active ? "running" : stopped ? (scan.status === "failed" ? "failed" : "skipped") : "pending";
    else if (stopped) status = "skipped";
    return { ...pendingStage(name), status };
  });
  const lv = (scan as Scan & { lab_verdict?: { level: LabVerdictLevel; headline: string; score: number } | null }).lab_verdict;
  let verdict: LabVerdict | null = lv ? { level: lv.level, headline: lv.headline, reasons: [], next_steps: [], score: lv.score ?? 0 } : null;
  if (!verdict && scan.status === "failed") verdict = { level: "failed", headline: scan.error || "Processing failed", reasons: [], next_steps: [], score: 0 };
  return {
    scan, job: null, input: { kind: scan.kind, files: [] }, run_id: null, started_at: null, stages, verdict,
    twin_id: scan.twin_id, capabilities: { sfm_cpu: false, mono_depth: false, person_detector: null, face_blur: false },
  };
}

/** One line for a stage card without a summary of its own. */
export function stagePlaceholder(stage: LabStage, stages: LabStage[]): string | null {
  if (stage.status === "pending") return stageInfo(stage.name)?.what ?? null;
  if (stage.status === "skipped") {
    const i = stages.indexOf(stage);
    const stopped = stages.slice(0, Math.max(0, i)).some((s) => s.status === "failed");
    return stopped ? "Not reached: the run stopped at an earlier step." : "Not needed for this capture.";
  }
  return null;
}

/** A failed run's headline in the Lab's voice: "Hmm — not enough overlap between photos". */
export function failureHeadline(headline: string): string {
  const h = headline.trim();
  if (!h || /^hmm\b/i.test(h)) return h;
  // lower-case an ordinary capitalised first word only ("Not" → "not", but keep "COLMAP", "SfM", "ArUco")
  const first = h.split(/\s/, 1)[0];
  const lead = /^[A-Z][a-z'’-]*[,:;]?$/.test(first) ? h.charAt(0).toLowerCase() + h.slice(1) : h;
  return `Hmm — ${lead}`;
}

/** Plain-language wait message for the in-progress hero. */
export function waitingHeadline(lab: LabResponse): string {
  switch (lab.scan.status) {
    case "uploading": return "Waiting for the upload to finish";
    case "queued": return "In the queue — starting in a moment";
    case "cancelling": return "Stopping…";
    default: {
      const s = currentStage(lab);
      return s ? `${s.title || stageInfo(s.name)?.title || s.name}…` : "Working on it…";
    }
  }
}

export function stepOf(lab: LabResponse): { index: number; total: number } | null {
  const s = currentStage(lab);
  if (!s) return null;
  const index = lab.stages.findIndex((x) => x.name === s.name);
  return index >= 0 ? { index: index + 1, total: lab.stages.length } : null;
}

/** "3 min 05 s" etc. (re-exported so components only import the Lab model). */
export const duration = fmtDuration;

/** Compact duration for narrow columns: "48 s", "3m 16s", "1h 05m". */
export function shortDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0 || seconds < 60) return fmtDuration(seconds);
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  return h > 0 ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m ${String(total % 60).padStart(2, "0")}s`;
}
