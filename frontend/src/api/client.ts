import { useAuth } from "../store/auth";
import type { CaptureHints, Scan, ScanCreated, ScanKind, UploadSession } from "./types";

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  constructor(public status: number, message: string, public detail?: unknown, public code?: string) {
    super(message);
  }
}

function errorMessage(status: number, body: any): { message: string; code?: string } {
  const d = body?.detail;
  if (typeof d === "string") return { message: d };
  if (Array.isArray(d)) {
    // FastAPI validation errors
    const parts = d.slice(0, 3).map((e: any) => `${(e.loc || []).slice(1).join(".")}: ${e.msg}`);
    return { message: parts.join("; ") || "Invalid request" };
  }
  if (d && typeof d === "object") {
    const problems = Array.isArray(d.problems) ? ` (${d.problems.join("; ")})` : "";
    return { message: (d.message || d.code || "Request failed") + problems, code: d.code };
  }
  return { message: status === 0 ? "Network error" : `Request failed (${status})` };
}

/** The `hint` of a structured API error (`detail.hint`), e.g. how to export HEIC photos as JPEG. */
export function errorHint(error: unknown): string | null {
  const d = error instanceof ApiError ? error.detail : null;
  const hint = d && typeof d === "object" ? (d as { hint?: unknown }).hint : null;
  return typeof hint === "string" && hint ? hint : null;
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined | null>;
  signal?: AbortSignal;
  headers?: Record<string, string>;
  raw?: boolean;
  /** skip the signed-in user's token (share-link pages authenticate with X-Share-Token only) */
  anonymous?: boolean;
}

export function authHeaders(): Record<string, string> {
  const { token, share } = useAuth.getState();
  if (token) return { Authorization: `Bearer ${token}` };
  if (share) return { "X-Share-Token": share };
  return {};
}

const SESSION_EXPIRED = "Your session expired. Please sign in again.";

export async function request<T = any>(path: string, opts: RequestOptions = {}): Promise<T> {
  const url = new URL(API_BASE + path, window.location.origin);
  for (const [k, v] of Object.entries(opts.query || {})) if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  const headers: Record<string, string> = { ...(opts.anonymous ? {} : authHeaders()), ...(opts.headers || {}) };
  let body: BodyInit | undefined;
  if (opts.body instanceof FormData || opts.body instanceof Blob || opts.body instanceof ArrayBuffer) body = opts.body as BodyInit;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  let res: Response;
  try {
    res = await fetch(url, { method: opts.method || (body ? "POST" : "GET"), headers, body, signal: opts.signal });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "Cannot reach the server. Check your connection.");
  }
  if (opts.raw) {
    if (!res.ok) throw new ApiError(res.status, `Request failed (${res.status})`);
    return res as unknown as T;
  }
  const text = await res.text();
  let data: any = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = text; }
  }
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/auth/login") && useAuth.getState().token) useAuth.getState().logout(SESSION_EXPIRED);
    const { message, code } = errorMessage(res.status, data);
    throw new ApiError(res.status, message, data?.detail, code);
  }
  return data as T;
}

export const api = {
  get: <T = any>(p: string, query?: RequestOptions["query"], signal?: AbortSignal) => request<T>(p, { query, signal }),
  post: <T = any>(p: string, body?: unknown, query?: RequestOptions["query"]) => request<T>(p, { method: "POST", body: body ?? {}, query }),
  put: <T = any>(p: string, body?: unknown) => request<T>(p, { method: "PUT", body }),
  patch: <T = any>(p: string, body?: unknown) => request<T>(p, { method: "PATCH", body }),
  del: <T = any>(p: string) => request<T>(p, { method: "DELETE" }),
};

/** Downloads a file from an authenticated endpoint (exports, reports). */
export async function download(path: string, fallbackName: string, init?: { method?: string; body?: unknown }): Promise<void> {
  const res = await request<Response>(path, { raw: true, method: init?.method, body: init?.body });
  const cd = res.headers.get("content-disposition") || "";
  const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  const plain = /filename="?([^";]+)"?/i.exec(cd);
  const name = star ? decodeURIComponent(star[1]) : plain ? plain[1] : fallbackName;
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30_000);
}

export function wsUrl(path: string): string {
  const { token, share } = useAuth.getState();
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  const q = token ? `token=${encodeURIComponent(token)}` : share ? `share=${encodeURIComponent(share)}` : "";
  return `${proto}://${window.location.host}${API_BASE}${path}?${q}`;
}

/** Polls a job until it finishes. */
export async function waitForJob(jobId: string, onProgress?: (p: number, msg: string | null) => void, signal?: AbortSignal) {
  for (;;) {
    if (signal?.aborted) throw new DOMException("aborted", "AbortError");
    const job = await api.get(`/jobs/${jobId}`);
    onProgress?.(job.progress, job.message || job.stage);
    if (["done", "failed", "cancelled"].includes(job.status)) return job;
    await new Promise((r) => setTimeout(r, 1200));
  }
}

// ------------------------------------------------------------------------------------------- resumable uploads
// Protocol (docs/CAPTURE_BUNDLE.md): POST /spaces/{id}/scans declares the files, PUT /scans/{id}/files/{name}?offset=
// appends chunks, GET /scans/{id}/upload reports what the server holds, POST /scans/{id}/complete validates and queues.

export type PhotoExt = "jpg" | "jpeg" | "png" | "webp";
/** Photo-set files are renamed in upload order: photo_0001.jpg, photo_0002.png, … */
export type PhotoUploadName = `photo_${string}.${PhotoExt}`;
export type VideoUploadName = "video.mp4" | "video.mov" | "video.webm";
export type UploadName = VideoUploadName | "manifest.json" | "frames.jsonl" | "depth.zip" | PhotoUploadName;
export interface UploadFile { name: UploadName; file: Blob }
export interface UploadProgress {
  /** bytes the server holds, of `total` */
  sent: number;
  total: number;
  /** the file that progressed last ("" while creating and verifying) */
  file: string;
  phase: "creating" | "uploading" | "verifying" | "done";
  /** files the server holds completely, of `filesTotal` */
  filesDone: number;
  filesTotal: number;
  /** set as soon as the scan exists */
  scanId?: string;
  /** this call continues an earlier, interrupted upload of the same files */
  resumed?: boolean;
}
export interface UploadOptions {
  kind: ScanKind;
  /** the phone app's manifest.json content (required for phone captures, optional otherwise) */
  manifest?: Record<string, unknown>;
  captureHints?: CaptureHints;
  /** files sent at the same time (default 1; photo sets use 3) */
  concurrency?: number;
  onProgress?: (p: UploadProgress) => void;
  /** aborting pauses the upload; calling again with the same files resumes it */
  signal?: AbortSignal;
}
/** An upload this browser started but did not finish (kept for a week so it can be resumed). */
export interface UnfinishedUpload { scanId: string; spaceId: string; kind: string; files: number; bytes: number; at: number }

/** Photo sets: the API's limit, and the formats it reads (HEIC must be exported as JPEG first). */
export const MAX_PHOTOS = 600;
const PHOTO_TYPE_EXT: Record<string, PhotoExt> = { "image/jpeg": "jpg", "image/jpg": "jpg", "image/pjpeg": "jpg", "image/png": "png", "image/webp": "webp" };
const RESUME_KEY = "sdt.upload.resume";
const RESUME_TTL_MS = 7 * 24 * 3600 * 1000;
/** Chunks stay at or below 4 MiB (the server allows 8) so progress moves smoothly on slow links. */
const MAX_CHUNK = 4 * 1024 * 1024;
const MAX_RETRIES = 6;
const IN_FLIGHT = new Set(["queued", "processing", "cancelling", "review", "done"]);

type Named = { name?: string; type?: string };

/** Upload extension of a photo (by MIME type, then by file name), or null when the API cannot read it. */
export function photoExt(file: Named): PhotoExt | null {
  const byType = PHOTO_TYPE_EXT[(file.type || "").toLowerCase()];
  if (byType) return byType;
  const m = /\.(jpe?g|png|webp)$/i.exec(file.name || "");
  if (!m) return null;
  const ext = m[1].toLowerCase();
  return ext === "jpeg" ? "jpg" : (ext as PhotoExt);
}

/** "photo_0007.jpg" for the 7th photo (1-based), or null for formats the API does not read. */
export function photoUploadName(index: number, file: Named): PhotoUploadName | null {
  const ext = photoExt(file);
  if (!ext || !Number.isInteger(index) || index < 1 || index > 9999) return null;
  return `photo_${String(index).padStart(4, "0")}.${ext}`;
}

/** HEIC/HEIF photos (iPhone default) must be exported as JPEG before upload. */
export function isHeic(file: Named): boolean {
  return /^image\/hei[cf]/i.test(file.type || "") || /\.hei[cf]$/i.test(file.name || "");
}

/** Upload name for a plain video ("video.webm" for browser recordings), or null for containers the API does not read. */
export function videoUploadName(file: Named): VideoUploadName | null {
  const type = (file.type || "").toLowerCase().split(";")[0].trim();
  if (type === "video/webm") return "video.webm";
  if (type === "video/quicktime") return "video.mov";
  if (type === "video/mp4" || type === "video/x-m4v") return "video.mp4";
  const m = /\.(mp4|m4v|mov|qt|webm)$/i.exec(file.name || "");
  if (!m) return null;
  const ext = m[1].toLowerCase();
  return ext === "webm" ? "video.webm" : ext === "mov" || ext === "qt" ? "video.mov" : "video.mp4";
}

/** cyrb53: a small, well-distributed 53-bit string hash (resume keys only; never security relevant). */
function hash53(text: string): string {
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < text.length; i++) {
    const ch = text.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
}

/** Identity of an upload: the space, the kind and every file's name, size and modification time. */
export function uploadFingerprint(spaceId: string, kind: string, files: UploadFile[]): string {
  const parts = files.map((f) => `${f.name}:${f.file.size}:${(f.file as File).lastModified ?? 0}`);
  return `${spaceId}:${kind}:${files.length}:${hash53([spaceId, kind, ...parts].join("|"))}`;
}

type ResumeEntry = { id: string; at: number; space?: string; kind?: string; n?: number; bytes?: number };

function readResume(now = Date.now()): Record<string, ResumeEntry> {
  let raw: unknown = null;
  try {
    raw = JSON.parse(localStorage.getItem(RESUME_KEY) || "{}");
  } catch {
    return {};
  }
  const out: Record<string, ResumeEntry> = {};
  if (!raw || typeof raw !== "object") return out;
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    const e = v as ResumeEntry; // legacy entries (plain scan-id strings) have no timestamp and are dropped
    if (e && typeof e === "object" && typeof e.id === "string" && now - (Number(e.at) || 0) < RESUME_TTL_MS) out[k] = e;
  }
  return out;
}

function writeResume(map: Record<string, ResumeEntry>) {
  try {
    if (Object.keys(map).length) localStorage.setItem(RESUME_KEY, JSON.stringify(map));
    else localStorage.removeItem(RESUME_KEY);
  } catch { /* private mode: uploads still work, they just cannot resume after a reload */ }
}

/** Uploads of this space that this browser started and did not finish. */
export function unfinishedUploads(spaceId: string): UnfinishedUpload[] {
  return Object.values(readResume())
    .filter((e) => e.space === spaceId)
    .map((e) => ({ scanId: e.id, spaceId, kind: e.kind || "", files: e.n || 0, bytes: e.bytes || 0, at: e.at }))
    .sort((a, b) => b.at - a.at);
}

/** Drops the resume entry of a scan (after it was discarded or completed elsewhere). */
export function forgetUpload(scanId: string) {
  const map = readResume();
  for (const [k, e] of Object.entries(map)) if (e.id === scanId) delete map[k];
  writeResume(map);
}

function forgetKey(key: string) {
  const map = readResume();
  delete map[key];
  writeResume(map);
}

const abortError = () => new DOMException("Upload paused", "AbortError");
const isAbort = (e: unknown) => (e as Error | null)?.name === "AbortError";

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(abortError());
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

/** Runs `fn` over `items` with at most `n` in flight; the first failure aborts `ctrl` and is rethrown. */
async function runPool<T>(items: T[], n: number, fn: (item: T) => Promise<void>, ctrl: AbortController): Promise<void> {
  let next = 0;
  let failure: { error: unknown } | null = null;
  const worker = async () => {
    while (!failure && next < items.length) {
      const item = items[next++];
      try {
        await fn(item);
      } catch (error) {
        if (!failure) {
          failure = { error };
          ctrl.abort();
        }
      }
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, Math.min(n, items.length)) }, worker));
  if (failure) throw (failure as { error: unknown }).error;
}

/** Sends one file from `offset` in chunks; retries transient failures with exponential backoff. */
async function sendFile(scanId: string, f: UploadFile, start: number, chunk: number, signal: AbortSignal, onChunk: (received: number) => void) {
  let offset = start;
  let failures = 0;
  const retry = async (error: string) => {
    failures += 1;
    if (failures > MAX_RETRIES) throw new ApiError(0, `${error}. The upload will continue from here when you try again.`);
    await sleep(Math.min(30_000, 1000 * 2 ** failures), signal);
  };
  while (offset < f.file.size) {
    if (signal.aborted) throw abortError();
    const part = f.file.slice(offset, Math.min(offset + chunk, f.file.size));
    let res: Response;
    try {
      res = await fetch(`${API_BASE}/scans/${scanId}/files/${encodeURIComponent(f.name)}?offset=${offset}`, {
        method: "PUT", body: part, signal, headers: { ...authHeaders(), "Content-Type": "application/octet-stream" },
      });
    } catch (e) {
      if (isAbort(e) || signal.aborted) throw abortError();
      await retry("The connection keeps dropping");
      continue;
    }
    const data = await res.json().catch(() => ({}));
    if (res.ok && Number.isFinite(Number(data?.received))) {
      offset = Number(data.received);
      failures = 0;
      onChunk(offset);
    } else if (res.status === 409 && data?.detail?.code === "offset_mismatch") {
      offset = Number(data.detail.received) || 0; // the server holds a different count: continue from there
      onChunk(offset);
    } else if (res.status === 401) {
      if (useAuth.getState().token) useAuth.getState().logout(SESSION_EXPIRED);
      throw new ApiError(401, SESSION_EXPIRED);
    } else if (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429) {
      const { message, code } = errorMessage(res.status, data);
      throw new ApiError(res.status, message, data?.detail, code);
    } else {
      await retry(`The server keeps failing (${res.status || "no response"})`);
    }
  }
}

const sameFiles = (session: UploadSession, files: UploadFile[]) =>
  session.files.length === files.length && files.every((f) => session.files.some((s) => s.name === f.name && s.size === f.file.size));

/**
 * Uploads a scan with the resumable protocol: chunked, `concurrency` files at a time, retrying transient errors.
 * The scan id is remembered per set of files, so after a pause (abort), a failure or a page reload, calling again
 * with the same files continues where the server stopped. Resolves with the queued scan.
 */
export async function uploadScan(spaceId: string, files: UploadFile[], opts: UploadOptions): Promise<Scan> {
  if (!files.length) throw new ApiError(422, "Choose at least one file to upload.");
  const total = files.reduce((s, f) => s + f.file.size, 0);
  const key = uploadFingerprint(spaceId, opts.kind, files);
  const received: Record<string, number> = {};
  const sent = () => files.reduce((s, f) => s + Math.min(f.file.size, received[f.name] ?? 0), 0);
  const done = () => files.filter((f) => (received[f.name] ?? 0) >= f.file.size).length;
  let scanId = readResume()[key]?.id ?? "";
  let resumed = false;
  const report = (phase: UploadProgress["phase"], file = "") =>
    opts.onProgress?.({ sent: sent(), total, file, phase, filesDone: done(), filesTotal: files.length, scanId: scanId || undefined, resumed });

  let session: UploadSession | null = null;
  if (scanId) {
    let existing: Scan | null = null;
    try {
      existing = await request<Scan>(`/scans/${scanId}`, { signal: opts.signal });
      if (existing.status === "uploading") {
        session = await request<UploadSession>(`/scans/${scanId}/upload`, { signal: opts.signal });
        if (!sameFiles(session, files)) session = null;
      }
    } catch (e) {
      if (isAbort(e)) throw e;
    }
    if (!session && existing && IN_FLIGHT.has(existing.status)) {
      // completed earlier: only the response was lost
      forgetKey(key);
      for (const f of files) received[f.name] = f.file.size;
      report("done");
      return existing;
    }
    if (session) resumed = true;
    else {
      scanId = "";
      forgetKey(key);
    }
  }
  if (!session) {
    report("creating");
    const created = await request<ScanCreated>(`/spaces/${spaceId}/scans`, {
      method: "POST", signal: opts.signal, body: {
        kind: opts.kind, owner_consent: true, manifest: opts.manifest, capture_hints: opts.captureHints,
        files: files.map((f) => ({ name: f.name, size: f.file.size })),
      },
    });
    scanId = created.scan.id;
    session = created.upload;
    const map = readResume();
    map[key] = { id: scanId, at: Date.now(), space: spaceId, kind: opts.kind, n: files.length, bytes: total };
    writeResume(map);
  }
  for (const f of session.files) received[f.name] = f.received;
  const chunk = Math.max(64 * 1024, Math.min(session.chunk_size || MAX_CHUNK, MAX_CHUNK));

  const ctrl = new AbortController();
  const onAbort = () => ctrl.abort();
  if (opts.signal?.aborted) throw abortError();
  opts.signal?.addEventListener("abort", onAbort);
  try {
    for (let pass = 0; ; pass++) {
      const todo = files.filter((f) => (received[f.name] ?? 0) < f.file.size);
      report("uploading");
      await runPool(todo, opts.concurrency ?? 1, (f) => sendFile(scanId, f, received[f.name] ?? 0, chunk, ctrl.signal, (n) => {
        received[f.name] = n;
        report("uploading", f.name);
      }), ctrl);
      if (opts.signal?.aborted) throw abortError();
      report("verifying");
      try {
        const scan = await request<Scan>(`/scans/${scanId}/complete`, { method: "POST", body: {}, signal: ctrl.signal });
        forgetKey(key);
        report("done");
        return scan;
      } catch (e) {
        if (e instanceof ApiError && e.status === 409 && e.code === "incomplete" && pass < 2) {
          // the server lost part of a file (e.g. staging was cleaned): send what is missing again
          const state = await request<UploadSession>(`/scans/${scanId}/upload`, { signal: ctrl.signal });
          for (const s of state.files) received[s.name] = s.received;
          continue;
        }
        if (e instanceof ApiError && e.status === 409 && e.code === "not_uploading") {
          const scan = await request<Scan>(`/scans/${scanId}`, { signal: ctrl.signal });
          forgetKey(key);
          report("done");
          return scan;
        }
        if (e instanceof ApiError && e.status === 422) {
          // the files themselves are unusable (unreadable photo, too short a video…): this scan can never complete
          forgetKey(key);
          request(`/scans/${scanId}/cancel`, { method: "POST", body: {} }).catch(() => undefined);
        }
        throw e;
      }
    }
  } catch (e) {
    if (isAbort(e)) throw abortError();
    throw e;
  } finally {
    opts.signal?.removeEventListener("abort", onAbort);
  }
}

/**
 * Uploads photos as a `photo_set` scan, renamed photo_0001.jpg… in the given order, three at a time.
 * Rejects HEIC and other formats the API cannot read before anything is sent.
 */
export async function uploadPhotos(spaceId: string, photos: Blob[], opts: Omit<UploadOptions, "kind" | "manifest"> = {}): Promise<Scan> {
  if (!photos.length) throw new ApiError(422, "Add at least one photo.");
  if (photos.length > MAX_PHOTOS) throw new ApiError(422, `A photo set holds at most ${MAX_PHOTOS} photos.`);
  const files = photos.map((file, i): UploadFile => {
    const name = photoUploadName(i + 1, file);
    const label = (file as File).name || `Photo ${i + 1}`;
    if (!name) throw new ApiError(422, isHeic(file) ? `${label} is a HEIC photo. Export it as JPEG first.` : `${label} is not a JPEG, PNG or WebP photo.`);
    return { name, file };
  });
  return uploadScan(spaceId, files, { ...opts, kind: "photo_set", concurrency: opts.concurrency ?? 3 });
}

/** Uploads one plain video (MP4, MOV or a browser's WebM recording) as a `video_upload` scan. */
export async function uploadVideo(spaceId: string, video: Blob, opts: Omit<UploadOptions, "kind" | "manifest" | "concurrency"> = {}): Promise<Scan> {
  const name = videoUploadName(video);
  if (!name) throw new ApiError(422, "Use an MP4, MOV or WebM video.");
  return uploadScan(spaceId, [{ name, file: video }], { ...opts, kind: "video_upload" });
}
