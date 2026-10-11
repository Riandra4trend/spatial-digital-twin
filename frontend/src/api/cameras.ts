// Cameras: CCTV/IP stream URLs, looped video files (virtual CCTV), browser devices (laptop / phone) and PRD 1 feeds.
// Mirrors backend/app/api/cameras.py + app/schemas/cameras.py (SPEC.md §2 A.4). `Camera` in ./types keeps the old,
// narrower shape; pages that manage cameras use `CameraFull` from here.
import { useAuth } from "../store/auth";
import { api, API_BASE, ApiError, authHeaders, request } from "./client";
import type { Camera, Vec2 } from "./types";

export type CameraSource = "prd1" | "rtsp" | "file" | "browser";
export type StreamState = "idle" | "connecting" | "running" | "error" | "stopped" | "waiting_device";
export type CameraRole = "customer" | "employee" | "unknown";

/** Sources the server streams itself (start/stop, previews); prd1 cameras are fed by PRD 1. */
export const STREAM_SOURCES: readonly CameraSource[] = ["rtsp", "file", "browser"];
export const isStreamSource = (s: string | null | undefined): boolean => STREAM_SOURCES.includes(s as CameraSource);

/** Stream settings; every key optional (server defaults: fps 4, confidence 0.45, customer, blur on, loop on, 200). */
export interface CameraSettings {
  fps_target?: number;
  conf_threshold?: number;
  default_role?: CameraRole;
  privacy_blur?: boolean;
  loop?: boolean;
  max_people?: number;
  roi?: Vec2[] | null;
}

export interface StreamStatus {
  enabled: boolean;
  state: StreamState;
  fps: number | null;
  detect_ms: number | null;
  people: number;
  last_frame_at: string | null;
  last_error: string | null;
  frame_size: [number, number] | null;
  latency_ms: number | null;
  detector: string | null;
  has_file: boolean;
  settings: CameraSettings;
  /** Browser cameras: what the device said in its hello ("iPhone Safari"). */
  device?: string | null;
}

/** `camera.calibration` as written by manual (4+ points) and automatic calibration. */
export interface CameraCalibration {
  method?: "manual" | "auto" | string;
  /** 3×3, image pixels → floor metres (plan frame, y up). */
  homography?: number[][];
  rms_error_m?: number;
  max_error_m?: number;
  quality?: "good" | "fair" | "poor" | string;
  points?: number;
  image_points?: Vec2[];
  floor_points?: Vec2[];
  image_size?: [number, number] | null;
  calibrated_at?: string;
  registration_score?: number;
  camera_height_m?: number;
  pose?: { R_wc?: number[][]; t_wc?: number[] } | null;
  auto_error?: string;
  hint?: string;
  [key: string]: unknown;
}

/** The full camera JSON (old `Camera` fields plus masked URL, floor coverage and live stream status). */
export type CameraFull = Omit<Camera, "source" | "calibration" | "image_size"> & {
  source: CameraSource;
  image_size: [number, number] | null;
  calibration: CameraCalibration | null;
  url_masked?: string | null;
  /** Field of view on the floor (plan metres), clipped to the plan; null until calibrated. */
  coverage?: Vec2[] | null;
  /** null for prd1 cameras. */
  stream?: StreamStatus | null;
};

/** `GET /cameras/{id}/stream`: status plus signed, relative preview (MJPEG) and snapshot URLs (valid ≥ 10 min). */
export interface StreamInfo extends StreamStatus {
  camera_id: string;
  preview_url: string;
  snapshot_url: string;
}

export interface CameraTestResult {
  ok: boolean;
  width: number | null;
  height: number | null;
  fps: number | null;
  ms: number;
  /** data:image/jpeg;base64,… (blurred, ≤ 960 px) */
  snapshot: string | null;
  error: string | null;
}

/** A people-free calibration still (signed, relative URL). */
export interface StillInfo { url: string; width: number; height: number }

export interface Pairing { token: string; path: string; expires_at: string }

export interface LanInfo { hosts: string[]; api_port: number | null; https_hint: string }

export interface CameraCreate {
  name: string;
  source: CameraSource;
  external_id?: string | null;
  rtsp_url?: string | null;
  level_id?: string;
  image_size?: [number, number] | null;
  settings?: CameraSettings;
}

export interface CameraPatch {
  name?: string;
  external_id?: string | null;
  rtsp_url?: string;
  level_id?: string;
  image_size?: [number, number] | null;
  /** Partial: only the given keys change; null resets a key to its default. */
  settings?: { [K in keyof CameraSettings]?: CameraSettings[K] | null };
}

export interface ManualCalibration { image_points: Vec2[]; floor_points: Vec2[]; image_size?: [number, number] | null }

// ------------------------------------------------------------------------------------------- browser push protocol
export interface PushDetection {
  /** Tracker id, stable while the person stays in view ("b3"). */
  id: string;
  /** x1, y1, x2, y2 in frame pixels. */
  bbox: [number, number, number, number];
  score: number;
  /** Floor position (plan metres), null when the camera is not calibrated or the point is off the plan. */
  floor: Vec2 | null;
}

export interface PushResult {
  type: "result";
  seq: number;
  t: number;
  frame_size: [number, number];
  people: number;
  detect_ms: number | null;
  calibrated: boolean;
  detections: PushDetection[];
  warning?: string;
}

export interface PushError { type: "error"; message: string }
export type PushMessage = PushResult | PushError;

/** WebSocket close codes of `/cameras/{id}/push`. */
export const PUSH_CLOSE = { badToken: 4401, forbidden: 4403, notFound: 4404, stopped: 4409 } as const;

// ------------------------------------------------------------------------------------------- calls
async function orNull<T>(p: Promise<T>): Promise<T | null> {
  try {
    return await p;
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export const camerasApi = {
  list: (spaceId: string, signal?: AbortSignal) => api.get<CameraFull[]>(`/spaces/${spaceId}/cameras`, undefined, signal),
  get: (id: string) => api.get<CameraFull>(`/cameras/${id}`),
  create: (spaceId: string, body: CameraCreate) => api.post<CameraFull>(`/spaces/${spaceId}/cameras`, body),
  update: (id: string, patch: CameraPatch) => api.patch<CameraFull>(`/cameras/${id}`, patch),
  remove: (id: string) => api.del<null>(`/cameras/${id}`),
  /** Opens the URL / video once on the server (6 s timeouts) and returns a blurred snapshot. rtsp and file only. */
  test: (id: string) => api.post<CameraTestResult>(`/cameras/${id}/test`),
  start: (id: string) => api.post<CameraFull>(`/cameras/${id}/stream/start`),
  stop: (id: string) => api.post<CameraFull>(`/cameras/${id}/stream/stop`),
  stream: (id: string) => api.get<StreamInfo>(`/cameras/${id}/stream`),
  /** Median of ~15 frames over ≤ 8 s (people fade out); rtsp and file only. */
  captureStill: (id: string) => api.post<StillInfo>(`/cameras/${id}/still`),
  uploadStill: (id: string, image: Blob, name = "still.jpg") => {
    const form = new FormData();
    form.append("file", image, name);
    return request<StillInfo>(`/cameras/${id}/still/upload`, { method: "POST", body: form });
  },
  /** The stored calibration still, or null when there is none. */
  still: (id: string) => orNull(api.get<StillInfo>(`/cameras/${id}/still`)),
  calibrateManual: (id: string, body: ManualCalibration) => api.post<CameraFull>(`/cameras/${id}/calibrate/manual`, body),
  /** 202 {job_id}: poll with waitForJob. rtsp and file only. */
  calibrateAuto: (id: string) => api.post<{ job_id: string }>(`/cameras/${id}/calibrate/auto`),
  floorPolygon: (id: string) => api.get<{ polygon: Vec2[] | null }>(`/cameras/${id}/floor-polygon`),
  /** A 12-hour token that lets a phone push frames without signing in (browser cameras only). */
  pairing: (id: string) => api.post<Pairing>(`/cameras/${id}/pairing`),
  /** This server's LAN addresses (so a phone on the same Wi-Fi can open the app). */
  lan: () => api.get<LanInfo>("/system/lan"),
};

/** Human message of an error body (FastAPI `detail` string, validation list or {message, code}). */
function detailMessage(status: number, body: unknown): { message: string; code?: string; detail?: unknown } {
  const d = (body as { detail?: unknown } | null)?.detail;
  if (typeof d === "string") return { message: d, detail: d };
  if (Array.isArray(d)) {
    const first = d[0] as { msg?: string } | undefined;
    return { message: first?.msg || "Invalid request", detail: d };
  }
  if (d && typeof d === "object") {
    const o = d as { message?: string; code?: string };
    return { message: o.message || o.code || "Request failed", code: o.code, detail: d };
  }
  if (status === 413) return { message: "The file is too large" };
  return { message: status === 0 ? "Network error" : `Request failed (${status})` };
}

/**
 * Uploads the looped video of a `file` camera (multipart field `file`; mp4, mov, webm, avi or mkv, ≤ 1 GiB) with
 * upload progress. Rejects with ApiError (or an AbortError when `signal` aborts).
 */
export function uploadCameraVideo(cameraId: string, file: File, opts: {
  onProgress?: (sent: number, total: number) => void; signal?: AbortSignal;
} = {}): Promise<CameraFull> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/cameras/${cameraId}/video`);
    for (const [k, v] of Object.entries(authHeaders())) xhr.setRequestHeader(k, v);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onProgress?.(e.loaded, e.total);
    };
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        body = xhr.responseText;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body as CameraFull);
        return;
      }
      if (xhr.status === 401 && useAuth.getState().token) useAuth.getState().logout("Your session expired. Please sign in again.");
      const { message, code, detail } = detailMessage(xhr.status, body);
      reject(new ApiError(xhr.status, message, detail, code));
    };
    xhr.onerror = () => reject(new ApiError(0, "Cannot reach the server. Check your connection."));
    xhr.onabort = () => reject(new DOMException("Upload cancelled", "AbortError"));
    if (opts.signal) {
      if (opts.signal.aborted) {
        reject(new DOMException("Upload cancelled", "AbortError"));
        return;
      }
      opts.signal.addEventListener("abort", () => xhr.abort(), { once: true });
    }
    const form = new FormData();
    form.append("file", file, file.name);
    xhr.send(form);
  });
}

/**
 * WebSocket URL of `/cameras/{id}/push` on this origin (the dev server proxies /api with ws:true). A pairing token
 * (`?pair=`, phones without a session) wins over the signed-in user's token.
 */
export function pushSocketUrl(cameraId: string, auth: { pair?: string | null; token?: string | null },
  loc: { protocol: string; host: string } = window.location): string {
  const proto = loc.protocol === "https:" ? "wss" : "ws";
  const q = auth.pair ? `pair=${encodeURIComponent(auth.pair)}` : auth.token ? `token=${encodeURIComponent(auth.token)}` : "";
  return `${proto}://${loc.host}${API_BASE}/cameras/${encodeURIComponent(cameraId)}/push${q ? `?${q}` : ""}`;
}
