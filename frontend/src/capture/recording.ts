/** Recording rules: the API needs at least 5 s; 20 s or more covers a small room; we stop at 10 min. */
export const MIN_RECORD_S = 5;
export const GOOD_RECORD_S = 20;
export const MAX_RECORD_S = 600;

/**
 * Container/codec for MediaRecorder, in order of preference: VP8 WebM (light to encode on phones and readable by
 * the server's OpenCV), VP9, any WebM, then MP4 (Safari). Null when the browser cannot record video at all.
 */
export function pickRecorderMime(isTypeSupported: (type: string) => boolean): string | null {
  const candidates = ["video/webm;codecs=vp8", "video/webm;codecs=vp9", "video/webm", "video/mp4;codecs=avc1", "video/mp4"];
  for (const c of candidates) {
    try {
      if (isTypeSupported(c)) return c;
    } catch { /* some browsers throw for unknown types */ }
  }
  return null;
}

/** "0:07", "1:05", "12:30". */
export function fmtClock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export type MotionLevel = "unknown" | "calm" | "brisk" | "fast";

/**
 * Smooths DeviceMotion samples into a pace level. Turning quickly (rotation rate, deg/s) is what blurs a
 * walkthrough, so it weighs most; jerky steps (acceleration without gravity, m/s²) count too.
 */
export class MotionMeter {
  private rot = 0;
  private acc = 0;
  private last = 0;
  private samples = 0;

  constructor(private halfLifeMs = 600) {}

  push(sample: { rotationRate?: number | null; acceleration?: number | null; t: number }) {
    const dt = this.samples ? Math.max(1, sample.t - this.last) : this.halfLifeMs;
    const k = 1 - Math.pow(0.5, dt / this.halfLifeMs);
    if (sample.rotationRate !== null && sample.rotationRate !== undefined && Number.isFinite(sample.rotationRate)) {
      this.rot += (Math.abs(sample.rotationRate) - this.rot) * k;
    }
    if (sample.acceleration !== null && sample.acceleration !== undefined && Number.isFinite(sample.acceleration)) {
      this.acc += (Math.abs(sample.acceleration) - this.acc) * k;
    }
    this.last = sample.t;
    this.samples += 1;
  }

  level(): MotionLevel {
    if (this.samples < 3) return "unknown";
    if (this.rot > 75 || this.acc > 3.2) return "fast";
    if (this.rot > 40 || this.acc > 1.8) return "brisk";
    return "calm";
  }
}

/** Magnitude of a DeviceMotion rotation rate (deg/s) or acceleration vector; null when the device gives none. */
export function magnitude(v: { alpha?: number | null; beta?: number | null; gamma?: number | null; x?: number | null; y?: number | null; z?: number | null } | null | undefined): number | null {
  if (!v) return null;
  const parts = [v.alpha, v.beta, v.gamma, v.x, v.y, v.z].filter((n): n is number => typeof n === "number" && Number.isFinite(n));
  return parts.length ? Math.sqrt(parts.reduce((s, n) => s + n * n, 0)) : null;
}

export interface Guidance { tone: "ok" | "warn" | "holo"; text: string }

/** What the overlay says while recording: pace first (from motion), then how long to keep going. */
export function recordingGuidance(elapsed: number, motion: MotionLevel): Guidance {
  if (motion === "fast") return { tone: "warn", text: "Slow down — turn gently" };
  if (elapsed < 3) return { tone: "holo", text: "Start in a corner and walk slowly along the walls" };
  if (motion === "brisk") return { tone: "warn", text: "A little slower helps the 3D" };
  if (elapsed < MIN_RECORD_S) return { tone: "holo", text: "Keep going — film every wall" };
  if (elapsed < GOOD_RECORD_S) return { tone: "holo", text: `Keep going — ${Math.ceil(GOOD_RECORD_S - elapsed)} s to a good scan` };
  if (elapsed < 120) return { tone: "ok", text: "Looking good! Stop when you've covered the room" };
  return { tone: "ok", text: "That's plenty — you can stop any time" };
}
