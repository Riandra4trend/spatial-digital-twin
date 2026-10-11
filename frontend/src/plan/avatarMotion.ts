// Smooth live avatars between hub snapshots (about 4 per second): each avatar glides to its new position over
// `smoothingMs`, fades in when it appears and out when it leaves, and leaves a short fading trail.
// Pure and clock-driven (`now` in ms) so it is easy to test; PlanCanvas drives it from requestAnimationFrame.
import type { Avatar, Vec2 } from "../api/types";

export interface MotionAvatar extends Avatar { opacity: number }

export interface MotionTrail {
  id: string;
  role: Avatar["role"];
  /** Oldest first; the last point is the avatar's current position. */
  points: Vec2[];
  /** Age of each point as a fraction of the trail length: 1 = about to vanish, 0 = now. */
  ages: number[];
}

export interface MotionFrame { avatars: MotionAvatar[]; trails: MotionTrail[] }

interface Track {
  avatar: Avatar;
  from: Vec2;
  to: Vec2;
  t0: number;
  born: number;
  gone: number | null;
  trail: { p: Vec2; t: number }[];
  /** The last recorded trail sample (kept after the trail fades, so standing people stop sampling). */
  sample: { p: Vec2; t: number } | null;
}

/** Jumps longer than this (metres) are not animated: the person was re-identified elsewhere. */
const TELEPORT_M = 3;
/** Trail samples are at least this far apart in time (ms) and space (m). */
const TRAIL_STEP_MS = 80;
const TRAIL_STEP_M = 0.02;

export class AvatarMotion {
  private tracks = new Map<string, Track>();

  constructor(public smoothingMs = 250, public trailMs = 2500, public fadeMs = 300) {}

  private at(tr: Track, now: number): Vec2 {
    if (this.smoothingMs <= 0) return tr.to;
    const k = Math.min(1, Math.max(0, (now - tr.t0) / this.smoothingMs));
    return [tr.from[0] + (tr.to[0] - tr.from[0]) * k, tr.from[1] + (tr.to[1] - tr.from[1]) * k];
  }

  /** A new snapshot of the people on the plan, received at `now`. */
  update(avatars: Avatar[], now: number): void {
    const seen = new Set<string>();
    for (const a of avatars) {
      if (!Number.isFinite(a.x) || !Number.isFinite(a.y)) continue;
      seen.add(a.id);
      const pos: Vec2 = [a.x, a.y];
      const tr = this.tracks.get(a.id);
      if (!tr || tr.gone !== null) {
        this.tracks.set(a.id, { avatar: a, from: pos, to: pos, t0: now, born: now, gone: null, trail: tr?.trail ?? [], sample: null });
        continue;
      }
      const cur = this.at(tr, now);
      if (Math.hypot(pos[0] - cur[0], pos[1] - cur[1]) > TELEPORT_M) {
        tr.from = pos;
        tr.trail = [];
        tr.sample = null;
      } else {
        tr.from = cur;
      }
      tr.to = pos;
      tr.t0 = now;
      tr.avatar = a;
    }
    for (const tr of this.tracks.values()) if (tr.gone === null && !seen.has(tr.avatar.id)) tr.gone = now;
  }

  /** Positions, opacities and trails at `now` (records trail samples; call once per animation frame). */
  frame(now: number): MotionFrame {
    const avatars: MotionAvatar[] = [];
    const trails: MotionTrail[] = [];
    for (const [id, tr] of this.tracks) {
      if (tr.gone !== null && now - tr.gone > Math.max(this.fadeMs, this.trailMs)) {
        this.tracks.delete(id);
        continue;
      }
      const p = this.at(tr, now);
      if (this.trailMs > 0) {
        const last = tr.sample;
        if (tr.gone === null && (!last || (now - last.t >= TRAIL_STEP_MS && Math.hypot(p[0] - last.p[0], p[1] - last.p[1]) > TRAIL_STEP_M))) {
          tr.sample = { p, t: now };
          tr.trail.push(tr.sample);
        }
        while (tr.trail.length && now - tr.trail[0].t > this.trailMs) tr.trail.shift();
      }
      const fadeIn = this.fadeMs > 0 ? Math.min(1, (now - tr.born) / this.fadeMs) : 1;
      const fadeOut = tr.gone === null ? 1 : this.fadeMs > 0 ? Math.max(0, 1 - (now - tr.gone) / this.fadeMs) : 0;
      const opacity = Math.max(0, Math.min(1, fadeIn * fadeOut));
      if (opacity > 0) avatars.push({ ...tr.avatar, x: p[0], y: p[1], opacity });
      if (tr.trail.length) {
        const pts = tr.trail.map((s) => s.p);
        const ages = tr.trail.map((s) => Math.min(1, Math.max(0, (now - s.t) / this.trailMs)));
        const head = tr.gone === null ? p : pts[pts.length - 1];
        trails.push({ id, role: tr.avatar.role, points: [...pts, head], ages: [...ages, 0] });
      }
    }
    return { avatars, trails };
  }

  /** True while anything still moves, fades or has a visible trail (keep animating). */
  busy(now: number): boolean {
    for (const tr of this.tracks.values()) {
      if (tr.gone !== null || now - tr.born < this.fadeMs) return true;
      if (this.smoothingMs > 0 && now - tr.t0 < this.smoothingMs) return true;
      if (tr.trail.length && now - tr.trail[0].t <= this.trailMs) return true;
    }
    return false;
  }

  get size(): number {
    return this.tracks.size;
  }
}
