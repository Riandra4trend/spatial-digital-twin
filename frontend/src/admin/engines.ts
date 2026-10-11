import type { Capabilities, ModelInfo } from "../api/samples";

/**
 * ready: installed and usable · builtin: always there (no install) · missing: can be installed
 * needs_gpu: only on a GPU worker · needs_runtime: model present but a library is missing · unknown: older server.
 */
export type EngineStatus = "ready" | "builtin" | "missing" | "needs_gpu" | "needs_runtime" | "unknown";

export type EngineIcon = "gpu" | "colmap" | "cpu" | "depth" | "person" | "face" | "mono";

export interface Engine {
  id: string;
  group: "reconstruction" | "vision";
  icon: EngineIcon;
  title: string;
  purpose: string;
  status: EngineStatus;
  licence: string;
  /** Short technical detail shown in mono (model name, device…). */
  detail: string | null;
  /** Model to download when not installed (admin action). */
  modelId: string | null;
  sizeMb: number | null;
  /** A smaller alternative model ("Fast version"). */
  alt: { id: string; label: string; sizeMb: number } | null;
  /** How to get it when there is no download button. */
  hint: string | null;
  /** A download of one of its models that is still queued or running (resume watching it). */
  activeJobId: string | null;
  /** Why the last download of its model failed (raw job error). */
  lastError: string | null;
}

const ACTIVE = new Set(["queued", "running"]);

/** The running download among `models` (if any) and the latest failure of a model that is still missing. */
function jobState(...models: (ModelInfo | null)[]): Pick<Engine, "activeJobId" | "lastError"> {
  const present = models.filter((m): m is ModelInfo => !!m);
  const active = present.find((m) => m.job_id && m.job_status && ACTIVE.has(m.job_status));
  const failed = present.find((m) => !m.installed && m.job_status === "failed" && m.error);
  return { activeJobId: active?.job_id ?? null, lastError: active ? null : failed?.error ?? null };
}

const NO_JOB = { activeJobId: null, lastError: null } as const;

export const isUsable = (s: EngineStatus) => s === "ready" || s === "builtin";

const find = (models: ModelInfo[] | null, pred: (m: ModelInfo) => boolean) => (models ?? []).find(pred) ?? null;

/** The Engine room cards (SPEC_DESIGN §8) from `GET /ready` capabilities and `GET /system/models` (either may be null). */
export function buildEngines(caps: Capabilities | null, models: ModelInfo[] | null): Engine[] {
  const c: Capabilities = caps ?? {};
  const device = typeof c.torch_device === "string" && c.torch_device ? c.torch_device : null;
  const gpu = device === "cuda" || device === "mps";

  const mapanything: Engine = {
    id: "mapanything", group: "reconstruction", icon: "gpu",
    title: "MapAnything 3D (GPU)",
    purpose: "Rebuilds a room from any photos or video in one pass — the most robust engine, on an NVIDIA GPU.",
    status: c.mapanything ? "ready" : gpu ? "missing" : "needs_gpu",
    licence: "Apache-2.0",
    detail: c.mapanything ? (typeof c.mapanything_checkpoint === "string" ? c.mapanything_checkpoint : device) : device ? `PyTorch · ${device}` : null,
    modelId: null, sizeMb: null, alt: null,
    hint: c.mapanything ? null : gpu ? "Install the MapAnything extras on this GPU worker." : "Runs on a GPU worker with the GPU extras installed.",
    ...NO_JOB,
  };

  const colmap: Engine = {
    id: "colmap", group: "reconstruction", icon: "colmap",
    title: "COLMAP photogrammetry",
    purpose: "The classic structure-from-motion tool — a strong fallback for photo sets.",
    status: c.colmap ? "ready" : "missing",
    licence: "BSD-3-Clause",
    detail: c.colmap && c.glomap ? "with GLOMAP" : null,
    modelId: null, sizeMb: null, alt: null,
    hint: c.colmap ? null : "Install COLMAP and put it on the PATH (or set SDT_COLMAP_BIN).",
    ...NO_JOB,
  };

  const sfm: Engine = {
    id: "sfm_cpu", group: "reconstruction", icon: "cpu",
    title: "Photos & video on CPU",
    purpose: "Finds camera positions and 3D points in ordinary photos or video with OpenCV — no GPU needed.",
    status: c.sfm_cpu === true ? "builtin" : c.sfm_cpu === false ? "missing" : "unknown",
    licence: "Apache-2.0",
    detail: c.sfm_cpu === true ? "OpenCV SIFT + bundle adjustment" : null,
    modelId: null, sizeMb: null, alt: null,
    hint: c.sfm_cpu === undefined ? "Arrives with the next server update." : null,
    ...NO_JOB,
  };

  const fusion: Engine = {
    id: "depth_fusion", group: "reconstruction", icon: "depth",
    title: "Depth fusion",
    purpose: "Fuses depth frames from LiDAR phones and depth cameras into a measured 3D point cloud.",
    status: "builtin",
    licence: "",
    detail: null,
    modelId: null, sizeMb: null, alt: null, hint: null,
    ...NO_JOB,
  };

  const yoloS = find(models, (m) => m.id === "yolox-s");
  const yoloTiny = find(models, (m) => m.id === "yolox-tiny");
  const detectorName = typeof c.person_detector === "string" && c.person_detector ? c.person_detector : null;
  const personReady = !!(detectorName || yoloS?.installed || yoloTiny?.installed || c.person_detector_onnx);
  const person: Engine = {
    id: "person_detector", group: "vision", icon: "person",
    title: "Person detector",
    purpose: "Finds people in CCTV, video files and phone cameras, and hides them in scans.",
    status: personReady ? "ready" : "missing",
    licence: yoloS?.licence ?? yoloTiny?.licence ?? "Apache-2.0",
    detail: detectorName ?? (yoloS?.installed ? "yolox-s" : yoloTiny?.installed ? "yolox-tiny" : null),
    modelId: !personReady && yoloS ? yoloS.id : !personReady && yoloTiny ? yoloTiny.id : null,
    sizeMb: !personReady ? (yoloS ?? yoloTiny)?.size_mb ?? null : null,
    alt: !personReady && yoloS && yoloTiny ? { id: yoloTiny.id, label: "Fast version", sizeMb: yoloTiny.size_mb } : null,
    hint: personReady || yoloS || yoloTiny ? null : "Copy a YOLOX ONNX model into the server's models folder.",
    ...(personReady ? NO_JOB : jobState(yoloS, yoloTiny)),
  };

  const yunet = find(models, (m) => m.id === "yunet");
  const faceReady = !!(yunet?.installed || c.face_detector_onnx);
  const face: Engine = {
    id: "face_blur", group: "vision", icon: "face",
    title: "Face blur",
    purpose: "Blurs faces in stored frames, Pipeline Lab images and camera previews.",
    status: faceReady ? "ready" : "missing",
    licence: yunet?.licence ?? "MIT",
    detail: faceReady ? "YuNet" : null,
    modelId: !faceReady && yunet ? yunet.id : null,
    sizeMb: !faceReady && yunet ? yunet.size_mb : null,
    alt: null,
    hint: faceReady ? null : personReady ? "Until then, the top of each person box is blurred instead." : "Until then, previews that may show people stay hidden.",
    ...(faceReady ? NO_JOB : jobState(yunet)),
  };

  const depthModel = find(models, (m) => m.id.startsWith("depth-anything"));
  const monoInstalled = c.mono_depth === true || !!depthModel?.installed;
  const runtimeMissing = c.mono_depth !== true && !!depthModel?.installed && c.onnxruntime === false;
  const mono: Engine = {
    id: "mono_depth", group: "vision", icon: "mono",
    title: "Depth from one photo",
    purpose: "Estimates depth in metres from a single image — for 1–2 photo scans and camera auto-calibration.",
    status: runtimeMissing ? "needs_runtime" : monoInstalled ? "ready" : "missing",
    licence: depthModel?.licence ?? "Apache-2.0",
    detail: monoInstalled ? "Depth Anything V2 · metric indoor" : null,
    modelId: !monoInstalled && depthModel ? depthModel.id : null,
    sizeMb: !monoInstalled && depthModel ? depthModel.size_mb : null,
    alt: null,
    hint: runtimeMissing ? "Install onnxruntime on the server (pip install onnxruntime)." : null,
    ...(monoInstalled ? NO_JOB : jobState(depthModel)),
  };

  return [mapanything, colmap, sfm, fusion, person, face, mono];
}

/** "Running on CPU" / "GPU · cuda" for the Engine room summary. */
export function deviceLabel(caps: Capabilities | null): string {
  const d = caps && typeof caps.torch_device === "string" ? caps.torch_device : null;
  if (d === "cuda") return "NVIDIA GPU (CUDA)";
  if (d === "mps") return "Apple GPU (Metal)";
  return "Running on CPU";
}

/** Raw capability flags for the "Details" disclosure, as [name, display value] pairs in a stable order. */
export function rawFlags(caps: Capabilities | null): [string, string][] {
  if (!caps) return [];
  return Object.keys(caps).sort().map((k) => {
    const v = caps[k];
    const text = v === null || v === undefined ? "none" : typeof v === "object" ? JSON.stringify(v) : String(v);
    return [k, text];
  });
}
