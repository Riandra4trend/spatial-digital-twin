// Display rules for cameras shared by the Cameras page, the Live page and the device page: what state a camera is in
// (in plain words), how it is drawn on the plan, URL patterns of common CCTV brands and a quick URL check.
import type { CameraFull, CameraSource, StreamState } from "../api/cameras";
import type { Vec2 } from "../api/types";
import type { PlanCamera } from "../plan/PlanCanvas";
import { estimateCameraPose } from "./geometry";

export type CameraPhase =
  | "live"            // streaming and detecting
  | "connecting"      // opening the stream
  | "waiting_device"  // browser camera without a connected device
  | "error"           // the stream failed (it retries)
  | "stopped"         // switched off
  | "needs_video"     // a video-file camera without its video
  | "idle"            // enabled but the server is not streaming (streams turned off)
  | "external";       // PRD 1 feed: images never reach this server

export interface PhaseInfo {
  phase: CameraPhase;
  label: string;
  /** Badge modifier classes (`badge ${tone}`). */
  tone: string;
  /** A short, friendly explanation for tooltips and empty media. */
  hint: string;
  /** The server's own words about a problem (shown as a note), if any. */
  detail?: string | null;
}

const PHASES: Record<CameraPhase, Omit<PhaseInfo, "phase" | "hint">> = {
  live: { label: "Live", tone: "live" },
  connecting: { label: "Connecting", tone: "info shimmer" },
  waiting_device: { label: "Waiting for device", tone: "warn" },
  error: { label: "Offline", tone: "err" },
  stopped: { label: "Stopped", tone: "" },
  needs_video: { label: "Needs a video", tone: "warn" },
  idle: { label: "Idle", tone: "" },
  external: { label: "PRD 1 feed", tone: "info" },
};

export function cameraPhase(cam: Pick<CameraFull, "source" | "stream">): PhaseInfo {
  const st = cam.stream;
  const make = (phase: CameraPhase, hint: string): PhaseInfo => ({ phase, hint, ...PHASES[phase] });
  if (cam.source === "prd1" || !st) return make("external", "Detections arrive from PRD 1; no images reach this server.");
  if (!st.enabled) return make("stopped", "Start the camera to see people on the twin.");
  if (cam.source === "file" && !st.has_file) return make("needs_video", "Upload a video to loop as this camera.");
  const state: StreamState = st.state;
  switch (state) {
    case "running":
      return make("live", st.people ? `${st.people} ${st.people === 1 ? "person" : "people"} in view` : "Nobody in view right now");
    case "connecting":
      return make("connecting", "Opening the stream…");
    case "waiting_device":
      return make("waiting_device", "Open the camera page on a phone or laptop to start sending video.");
    case "error":
      return { ...make("error", "We can’t reach the camera — retrying on our own."), detail: st.last_error };
    case "stopped":
      return make("stopped", "Start the camera to see people on the twin.");
    default:
      return { ...make("idle", "Waiting for the server to start the stream."), detail: st.last_error };
  }
}

export const isCalibrated = (cam: Pick<CameraFull, "calibration">): boolean => !!cam.calibration?.homography;

export const SOURCE_LABEL: Record<CameraSource, string> = {
  rtsp: "CCTV / IP camera",
  file: "Video file",
  browser: "Browser device",
  prd1: "PRD 1 feed",
};

/** "5.8 fps · 240 ms" (empty parts dropped). */
export function streamNumbers(st: CameraFull["stream"]): string {
  if (!st) return "";
  const parts: string[] = [];
  if (st.fps !== null && st.fps !== undefined && Number.isFinite(st.fps)) parts.push(`${st.fps.toFixed(1)} fps`);
  if (st.latency_ms !== null && st.latency_ms !== undefined && Number.isFinite(st.latency_ms)) {
    parts.push(st.latency_ms >= 1000 ? `${(st.latency_ms / 1000).toFixed(1)} s` : `${Math.round(st.latency_ms)} ms`);
  }
  return parts.join(" · ");
}

/** Image size the calibration refers to (the clicked still), else the camera's image size. */
export function calibrationSize(cam: Pick<CameraFull, "calibration" | "image_size">): [number, number] | null {
  const s = cam.calibration?.image_size ?? cam.image_size;
  return s && s[0] > 0 && s[1] > 0 ? [s[0], s[1]] : null;
}

/** Where the camera hangs on the plan: the auto-calibration pose when known, else estimated from the homography. */
export function cameraPosition(cam: Pick<CameraFull, "calibration" | "image_size">): Vec2 | null {
  const t = cam.calibration?.pose?.t_wc;
  const R = cam.calibration?.pose?.R_wc;
  if (t && R && t.length === 3 && R.length === 3) {
    // camera centre C = -Rᵀ t (world → camera rotation/translation, plan frame z up)
    const C = [0, 1, 2].map((j) => -(R[0][j] * t[0] + R[1][j] * t[1] + R[2][j] * t[2]));
    if (C.every(Number.isFinite)) return [C[0], C[1]];
  }
  const H = cam.calibration?.homography;
  const size = calibrationSize(cam);
  if (!H || !size) return null;
  return estimateCameraPose(H, size[0], size[1])?.position ?? null;
}

/** A camera as PlanCanvas draws it. */
export function toPlanCamera(cam: CameraFull, extra?: Partial<PlanCamera>): PlanCamera {
  return {
    id: cam.id,
    name: cam.name,
    coverage: cam.coverage ?? null,
    position: cameraPosition(cam),
    live: cam.stream?.state === "running",
    ...extra,
  };
}

// ------------------------------------------------------------------------------------------- stream URLs
export interface UrlPattern { brand: string; url: string; note?: string }

/** Common stream URL shapes (credentials and addresses are placeholders to replace). */
export const URL_PATTERNS: UrlPattern[] = [
  { brand: "Hikvision", url: "rtsp://admin:password@192.168.1.64:554/Streaming/Channels/101", note: "101 = main stream, 102 = sub stream" },
  { brand: "Dahua / Amcrest", url: "rtsp://admin:password@192.168.1.108:554/cam/realmonitor?channel=1&subtype=0", note: "subtype=1 is the lighter sub stream" },
  { brand: "Reolink", url: "rtsp://admin:password@192.168.1.20:554/h264Preview_01_main", note: "_sub for the sub stream" },
  { brand: "Generic MJPEG", url: "http://192.168.1.30/video.mjpg", note: "many IP cameras and phone webcam apps" },
  { brand: "HLS stream", url: "https://cameras.example.com/lobby/index.m3u8" },
];

const SCHEMES = ["rtsp:", "rtsps:", "http:", "https:"];

/**
 * Quick check before sending a URL to the server (which validates it properly and decides which hosts it may open).
 * Returns a friendly problem, or null when the URL looks usable.
 */
export function checkStreamUrl(raw: string): string | null {
  const v = raw.trim();
  if (!v) return "Enter the camera's stream address";
  if (/\s/.test(v)) return "The address cannot contain spaces";
  let u: URL;
  try {
    u = new URL(v);
  } catch {
    return "That doesn't look like an address — it should start with rtsp:// or http://";
  }
  if (!SCHEMES.includes(u.protocol)) return "Use an rtsp://, rtsps://, http:// or https:// address";
  if (!u.hostname) return "The address needs a camera host, like 192.168.1.64";
  return null;
}

/** True when this page is opened on the computer itself (phones cannot reach "localhost"). */
export const isLocalHostname = (h: string): boolean =>
  h === "localhost" || h === "::1" || h === "[::1]" || /^127\./.test(h) || h.endsWith(".localhost");

/**
 * What a browser camera says about itself, for people: the server joins the device's hello as
 * "Android Chrome · environment"; the camera-facing part becomes "back camera" / "front camera".
 */
export function deviceLabel(device: string): string {
  const facing: Record<string, string> = { environment: "back camera", user: "front camera", left: "left camera", right: "right camera" };
  return device.split(" · ").map((part) => facing[part.trim().toLowerCase()] ?? part).join(" · ");
}

/** Device page link for a browser camera, with a pairing token for phones. */
export function deviceLink(origin: string, cameraId: string, pairToken?: string | null): string {
  return `${origin.replace(/\/+$/, "")}/device/${encodeURIComponent(cameraId)}${pairToken ? `?pair=${encodeURIComponent(pairToken)}` : ""}`;
}

/** "phone" on touch-first devices, else "computer" (for copy such as "Use this phone's camera"). */
export function thisDeviceWord(): "phone" | "computer" {
  if (typeof navigator === "undefined") return "computer";
  const touch = typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse) and (hover: none)").matches;
  return /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent) || touch ? "phone" : "computer";
}

/** Short device description for the push hello ("iPhone Safari", "Android Chrome", "Windows Edge"). */
export function describeDevice(ua: string): string {
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android"
    : /Mac OS X|Macintosh/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /CrOS/.test(ua) ? "Chromebook" : /Linux/.test(ua) ? "Linux" : "Device";
  const browser = /Edg\//.test(ua) ? "Edge" : /OPR\/|Opera/.test(ua) ? "Opera" : /SamsungBrowser/.test(ua) ? "Samsung Internet"
    : /Firefox\/|FxiOS/.test(ua) ? "Firefox" : /CriOS|Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "browser";
  return `${os} ${browser}`;
}
