/** Upload speed (bytes/s) smoothed over a few seconds, and the time left at that speed. */
export class RateMeter {
  private lastBytes = 0;
  private lastT = 0;
  private bps = 0;
  private started = false;

  constructor(private halfLifeMs = 4000) {}

  /** Records the total bytes sent so far at time `t` (ms). */
  push(totalBytes: number, t: number) {
    if (!this.started) {
      this.started = true;
      this.lastBytes = totalBytes;
      this.lastT = t;
      return;
    }
    const dt = t - this.lastT;
    if (dt <= 0) return;
    const delta = totalBytes - this.lastBytes;
    this.lastBytes = totalBytes;
    this.lastT = t;
    if (delta < 0) return; // resumed from another offset: ignore
    const instant = (delta * 1000) / dt;
    const k = this.bps === 0 ? 1 : 1 - Math.pow(0.5, dt / this.halfLifeMs);
    this.bps += (instant - this.bps) * k;
  }

  /** Bytes per second, or null before two samples. */
  rate(): number | null {
    return this.bps > 0 ? this.bps : null;
  }

  /** Seconds left for `remaining` bytes, or null when the speed is unknown. */
  eta(remaining: number): number | null {
    const r = this.rate();
    return r && remaining > 0 ? remaining / r : r ? 0 : null;
  }

  reset() {
    this.started = false;
    this.bps = 0;
  }
}
