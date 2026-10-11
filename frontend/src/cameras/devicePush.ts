// Streams a browser camera to the twin: JPEG frames over the `/cameras/{id}/push` WebSocket, about 3 per second and
// never faster than the server answers (each frame waits for the previous reply), with reconnects and friendly
// reasons when the server refuses. The React page (pages/DeviceCameraPage.tsx) only renders state.
import { PUSH_CLOSE, type PushMessage, type PushResult } from "../api/cameras";

export type PushState = "connecting" | "open" | "reconnecting" | "closed";

export interface PushStats {
  /** Results per second (smoothed). */
  fps: number | null;
  /** Send → result round trip, ms (smoothed). */
  rttMs: number | null;
  frameSize: [number, number] | null;
}

export interface PusherCallbacks {
  onState: (state: PushState, why?: { code: number; reason: string; message: string }) => void;
  onResult: (result: PushResult, stats: PushStats) => void;
  onError: (message: string) => void;
}

export interface PusherOptions {
  /** Target frames per second (the server caps at 8). */
  fps?: number;
  /** Longest side of the JPEG sent (px); the detector works at 640. */
  maxSide?: number;
  quality?: number;
  /** Sent once per connection: `{type: "hello", device, facing}`. */
  hello?: () => { device: string; facing: string };
  /** A reply that never comes frees the next frame after this many ms. */
  replyTimeoutMs?: number;
}

/** Size of the frame sent for a `w`×`h` video: scaled down to `maxSide`, never up. */
export function frameSize(w: number, h: number, maxSide: number): [number, number] {
  if (!(w > 0 && h > 0)) return [0, 0];
  const k = Math.min(1, maxSide / Math.max(w, h));
  return [Math.max(1, Math.round(w * k)), Math.max(1, Math.round(h * k))];
}

/** Milliseconds to wait before the next frame: at least the interval since the last send, never negative. */
export function nextDelay(lastSentAt: number | null, now: number, intervalMs: number): number {
  return lastSentAt === null ? 0 : Math.max(0, lastSentAt + intervalMs - now);
}

/** Exponential moving average that starts at the first sample. */
export const ema = (prev: number | null, sample: number, k = 0.25) => (prev === null ? sample : prev + (sample - prev) * k);

/** Friendly explanation of a close code; `fatal` ones are not retried. */
export function closeMessage(code: number, reason: string): { fatal: boolean; message: string } {
  const r = reason.trim();
  switch (code) {
    case PUSH_CLOSE.badToken:
      return { fatal: true, message: /expired/i.test(r) ? "This pairing code has expired. Scan a fresh QR code from the Cameras page." : "This link is not valid any more. Scan a fresh QR code from the Cameras page." };
    case PUSH_CLOSE.forbidden:
      return { fatal: true, message: r && !/permission/i.test(r) ? `${r.charAt(0).toUpperCase()}${r.slice(1)}.` : "This account may not stream cameras. Ask a manager or technician." };
    case PUSH_CLOSE.notFound:
      return { fatal: true, message: "This camera was removed from the space." };
    case PUSH_CLOSE.stopped:
      return { fatal: true, message: r ? `${r.charAt(0).toUpperCase()}${r.slice(1)}.` : "The camera was stopped on the Cameras page." };
    case 1000:
      return { fatal: true, message: "The connection was closed." };
    default:
      return { fatal: false, message: "Connection lost — reconnecting…" };
  }
}

export class DevicePusher {
  private ws: WebSocket | null = null;
  private canvas = document.createElement("canvas");
  private timer: ReturnType<typeof setTimeout> | undefined;
  private replyTimer: ReturnType<typeof setTimeout> | undefined;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private inFlight = false;
  private sentAt: number | null = null;
  private lastResultAt: number | null = null;
  private stats: PushStats = { fps: null, rttMs: null, frameSize: null };
  private attempt = 0;
  private stopped = false;
  private paused = false;
  private readonly opts: Required<Omit<PusherOptions, "hello">> & Pick<PusherOptions, "hello">;

  constructor(private url: string, private video: HTMLVideoElement, private cb: PusherCallbacks, opts: PusherOptions = {}) {
    this.opts = { fps: 3, maxSide: 960, quality: 0.7, replyTimeoutMs: 4000, ...opts };
  }

  start(): void {
    this.stopped = false;
    this.connect();
  }

  /** Stops sending frames (the connection stays open). */
  setPaused(paused: boolean): void {
    this.paused = paused;
    if (!paused) this.schedule();
  }

  /** Swaps the video element (camera switched). */
  setVideo(video: HTMLVideoElement): void {
    this.video = video;
  }

  stop(): void {
    this.stopped = true;
    clearTimeout(this.timer);
    clearTimeout(this.replyTimer);
    clearTimeout(this.retryTimer);
    const ws = this.ws;
    this.ws = null;
    if (ws && ws.readyState <= WebSocket.OPEN) ws.close(1000, "ended on the device");
  }

  private connect(): void {
    this.cb.onState(this.attempt ? "reconnecting" : "connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(this.url);
    } catch (e) {
      this.cb.onError((e as Error).message);
      this.retry();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.attempt = 0;
      this.inFlight = false;
      this.cb.onState("open");
      const hello = this.opts.hello?.();
      if (hello) ws.send(JSON.stringify({ type: "hello", ...hello }));
      this.schedule();
    };
    ws.onmessage = (e) => {
      if (this.ws !== ws || typeof e.data !== "string") return;
      let msg: PushMessage;
      try {
        msg = JSON.parse(e.data);
      } catch {
        return;
      }
      this.inFlight = false;
      clearTimeout(this.replyTimer);
      const now = performance.now();
      if (msg.type === "result") {
        if (this.sentAt !== null) this.stats.rttMs = ema(this.stats.rttMs, now - this.sentAt);
        if (this.lastResultAt !== null && now > this.lastResultAt) this.stats.fps = ema(this.stats.fps, 1000 / (now - this.lastResultAt));
        this.lastResultAt = now;
        this.stats.frameSize = msg.frame_size;
        this.cb.onResult(msg, { ...this.stats });
      } else if (msg.type === "error") {
        this.cb.onError(msg.message);
      }
      this.schedule();
    };
    ws.onclose = (e) => {
      if (this.ws !== ws) return;
      this.ws = null;
      clearTimeout(this.timer);
      clearTimeout(this.replyTimer);
      if (this.stopped) return;
      const { fatal, message } = closeMessage(e.code, e.reason || "");
      if (fatal) {
        this.stopped = true;
        this.cb.onState("closed", { code: e.code, reason: e.reason, message });
        return;
      }
      this.retry();
    };
  }

  private retry(): void {
    if (this.stopped) return;
    this.attempt += 1;
    this.cb.onState("reconnecting");
    this.retryTimer = setTimeout(() => this.connect(), Math.min(10_000, 1000 * 2 ** (this.attempt - 1)));
  }

  private schedule(): void {
    clearTimeout(this.timer);
    if (this.stopped || this.paused || this.inFlight || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.timer = setTimeout(() => this.send(), nextDelay(this.sentAt, performance.now(), 1000 / this.opts.fps));
  }

  private send(): void {
    const ws = this.ws;
    const v = this.video;
    if (this.stopped || this.paused || this.inFlight || !ws || ws.readyState !== WebSocket.OPEN) return;
    if (!v.videoWidth || !v.videoHeight || v.readyState < 2) {
      this.timer = setTimeout(() => this.send(), 200); // the camera is still warming up
      return;
    }
    const [w, h] = frameSize(v.videoWidth, v.videoHeight, this.opts.maxSide);
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    const ctx = this.canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(v, 0, 0, w, h);
    this.inFlight = true;
    this.canvas.toBlob((blob) => {
      if (!blob || this.ws !== ws || ws.readyState !== WebSocket.OPEN) {
        this.inFlight = false;
        return;
      }
      this.sentAt = performance.now();
      ws.send(blob);
      // a lost reply must not stall the stream
      this.replyTimer = setTimeout(() => {
        this.inFlight = false;
        this.schedule();
      }, this.opts.replyTimeoutMs);
    }, "image/jpeg", this.opts.quality);
  }
}
