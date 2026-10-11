// Real sample data, optional model files and server capabilities (SPEC §4, backend app/api/samples.py and /ready).
import { api } from "./client";
import type { Job, Scan } from "./types";

/** What a sample is loaded as (backend app/samples/catalog.py `SampleKind`). */
export type SampleKind = "rgbd_scan" | "video" | "photos" | "cctv";

/** Sample lifecycle as reported by `GET /samples`. */
export type SampleStatus = "not_fetched" | "fetched" | "loading" | "loaded" | "failed";

/** One entry of `GET /samples`. */
export interface SampleInfo {
  id: string;
  title: string;
  kind: SampleKind | (string & {});
  description: string;
  status: SampleStatus | (string & {});
  /** 0–1 while loading. */
  progress: number | null;
  job_id: string | null;
  space_id: string | null;
  scan_id: string | null;
  licence: string;
  attribution: string;
  size_mb: number;
  source_url: string;
  licence_url?: string | null;
  /** Still to download on this server (0 when cached or a local copy exists). */
  download_mb?: number | null;
  /** The sample to try first. */
  recommended?: boolean;
  /** phone_capture | video_upload | photo_set; null for camera samples. */
  scan_kind?: string | null;
  /** The demo space it loads into (found or created by name). */
  space_name?: string | null;
  /** Running load: download | prepare | create | finish, plus a human message. */
  stage?: string | null;
  message?: string | null;
  /** Why the last load failed. */
  error?: string | null;
  scan_status?: string | null;
  /** works | partial | failed */
  lab_verdict?: string | null;
  camera_id?: string | null;
  camera_calibrated?: boolean | null;
  twin_id?: string | null;
  published?: boolean | null;
}

/** One entry of `GET /system/models`. */
export interface ModelInfo {
  id: string;
  title: string;
  purpose: string;
  licence: string;
  size_mb: number;
  installed: boolean;
  optional?: boolean;
  licence_url?: string | null;
  source_url?: string | null;
  attribution?: string | null;
  /** Latest download job (poll GET /jobs/{id}) and its state. */
  job_id?: string | null;
  job_status?: string | null;
  progress?: number | null;
  /** Why the last download failed. */
  error?: string | null;
}

/** 202 response of the queued actions. */
export interface JobAccepted {
  job_id: string;
}

/**
 * Pipeline capabilities from `GET /ready` (`app/pipeline/capabilities.py`). Every key is optional because servers
 * of different versions report different sets; unknown keys are kept for the raw "Details" view.
 */
export interface Capabilities {
  torch_device?: string | null;
  mapanything?: boolean;
  mapanything_checkpoint?: string | null;
  rfdetr?: boolean;
  person_detector_onnx?: boolean;
  face_detector_onnx?: boolean;
  gsplat?: boolean;
  depth_anything?: boolean;
  colmap?: boolean;
  glomap?: boolean;
  open3d?: boolean;
  sfm_cpu?: boolean;
  mono_depth?: boolean;
  /** Name of the active person detector ("yolox-s" / "yolox-tiny"), or null. */
  person_detector?: string | null;
  onnxruntime?: boolean;
  face_blur?: boolean;
  [key: string]: unknown;
}

export interface ReadyInfo {
  status: string;
  database?: string;
  pipeline: Capabilities;
  region?: string | null;
}

/** `GET /ai/status`. */
export interface AiStatus {
  configured: boolean;
  tier?: string | null;
  models?: Record<string, string>;
  policy?: string[];
}

const enc = encodeURIComponent;

export const samplesApi = {
  list: () => api.get<SampleInfo[]>("/samples"),
  /** Queues `samples.load`; `publish` also confirms detected objects and publishes the twin when it is a scan. */
  load: (id: string, publish = true) => api.post<JobAccepted>(`/samples/${enc(id)}/load`, { publish }),
  scan: (id: string) => api.get<Scan & { lab_verdict?: { level?: string | null; headline?: string | null; score?: number | null } | null }>(`/scans/${enc(id)}`),
};

export const systemApi = {
  ready: () => api.get<ReadyInfo>("/ready"),
  models: () => api.get<ModelInfo[]>("/system/models"),
  /** Admin only: queues `models.download`. */
  downloadModel: (id: string) => api.post<JobAccepted>(`/system/models/${enc(id)}/download`),
  ai: () => api.get<AiStatus>("/ai/status"),
};

export const jobsApi = {
  get: (id: string, signal?: AbortSignal) => api.get<Job>(`/jobs/${enc(id)}`, undefined, signal),
  cancel: (id: string) => api.post<Job>(`/jobs/${enc(id)}/cancel`),
  list: (query: { limit?: number; status_?: string } = {}) => api.get<Job[]>("/jobs", query),
};
