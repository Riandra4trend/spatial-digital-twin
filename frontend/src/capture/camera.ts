import { pickRecorderMime } from "./recording";

export type Facing = "environment" | "user";

export interface DeviceSupport {
  /** https or localhost: browsers only offer the camera to secure pages */
  secure: boolean;
  /** getUserMedia is available (needs a secure page) */
  camera: boolean;
  /** MediaRecorder can record video, with this container/codec */
  recorderMime: string | null;
}

export function deviceSupport(): DeviceSupport {
  const secure = typeof window !== "undefined" && window.isSecureContext === true;
  const camera = secure && typeof navigator !== "undefined" && typeof navigator.mediaDevices?.getUserMedia === "function";
  const recorderMime = typeof MediaRecorder === "undefined" ? null : pickRecorderMime((t) => MediaRecorder.isTypeSupported(t));
  return { secure, camera, recorderMime };
}

/** Opens a camera without audio (nothing to hear in a room scan, and no microphone prompt). */
export function openCamera(facing: Facing, deviceId?: string): Promise<MediaStream> {
  const video: MediaTrackConstraints = {
    width: { ideal: 1920 },
    height: { ideal: 1080 },
    frameRate: { ideal: 30, max: 30 },
    ...(deviceId ? { deviceId: { exact: deviceId } } : { facingMode: { ideal: facing } }),
  };
  return navigator.mediaDevices.getUserMedia({ video, audio: false });
}

export function stopStream(stream: MediaStream | null | undefined) {
  stream?.getTracks().forEach((t) => t.stop());
}

/** Number of cameras (labels need permission, the count does not). */
export async function cameraCount(): Promise<number> {
  try {
    return (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput").length;
  } catch {
    return 0;
  }
}

/** A friendly explanation of a getUserMedia failure. */
export function cameraErrorText(error: unknown): { title: string; text: string } {
  const name = (error as { name?: string } | null)?.name ?? "";
  if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
    return { title: "Camera access is blocked", text: "Allow the camera for this site in your browser's settings (the camera icon in the address bar), then try again." };
  }
  if (name === "NotFoundError" || name === "OverconstrainedError" || name === "DevicesNotFoundError") {
    return { title: "No camera found", text: "Connect a camera, or upload photos or a video you already have." };
  }
  if (name === "NotReadableError" || name === "AbortError" || name === "TrackStartError") {
    return { title: "The camera is busy", text: "Another app or tab is using it. Close it and try again." };
  }
  return { title: "The camera didn't start", text: (error as Error)?.message || "Try again, or upload photos or a video instead." };
}

/** Keeps the screen on while recording (where supported); returns the release function. */
export async function keepScreenAwake(): Promise<() => void> {
  try {
    const lock = await (navigator as Navigator & { wakeLock?: { request: (t: "screen") => Promise<{ release: () => Promise<void> }> } }).wakeLock?.request("screen");
    return () => void lock?.release().catch(() => undefined);
  } catch {
    return () => undefined;
  }
}

/**
 * Asks for motion sensors where the browser requires it (iOS needs a tap first). Resolves true when DeviceMotion
 * events can arrive.
 */
export async function enableMotion(): Promise<boolean> {
  const DME = (typeof window !== "undefined" ? (window as unknown as { DeviceMotionEvent?: { requestPermission?: () => Promise<string> } }).DeviceMotionEvent : undefined);
  if (!DME) return false;
  if (typeof DME.requestPermission === "function") {
    try {
      return (await DME.requestPermission()) === "granted";
    } catch {
      return false;
    }
  }
  return true;
}

/** Grabs the current video frame as a JPEG file (quality 0.92), named shot_0001.jpg… */
export function grabFrame(video: HTMLVideoElement, index: number): Promise<File | null> {
  const w = video.videoWidth;
  const h = video.videoHeight;
  if (!w || !h) return Promise.resolve(null);
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return Promise.resolve(null);
  ctx.drawImage(video, 0, 0, w, h);
  return new Promise((resolve) => canvas.toBlob((blob) => {
    resolve(blob ? new File([blob], `shot_${String(index).padStart(4, "0")}.jpg`, { type: "image/jpeg", lastModified: Date.now() }) : null);
  }, "image/jpeg", 0.92));
}
