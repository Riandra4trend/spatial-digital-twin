import { describe, expect, it } from "vitest";

import type { Avatar } from "../api/types";
import { AvatarMotion } from "./avatarMotion";

const av = (id: string, x: number, y: number, role: Avatar["role"] = "customer"): Avatar =>
  ({ id, x, y, vx: 0, vy: 0, role, cameras: 1, level: "L0" });

describe("AvatarMotion", () => {
  it("glides between snapshots over the smoothing time", () => {
    const m = new AvatarMotion(250, 0, 0);
    m.update([av("a", 0, 0)], 0);
    expect(m.frame(0).avatars[0]).toMatchObject({ x: 0, y: 0 });
    m.update([av("a", 1, 2)], 1000);
    const half = m.frame(1125).avatars[0];
    expect(half.x).toBeCloseTo(0.5, 6);
    expect(half.y).toBeCloseTo(1, 6);
    expect(m.frame(1250).avatars[0]).toMatchObject({ x: 1, y: 2 });
    expect(m.frame(5000).avatars[0]).toMatchObject({ x: 1, y: 2 });
  });

  it("continues from where the avatar is when a snapshot arrives mid-glide", () => {
    const m = new AvatarMotion(200, 0, 0);
    m.update([av("a", 0, 0)], 0);
    m.update([av("a", 2, 0)], 1000);
    m.update([av("a", 2, 2)], 1100); // half way: at (1, 0)
    const p = m.frame(1200).avatars[0]; // half way from (1, 0) to (2, 2)
    expect(p.x).toBeCloseTo(1.5, 6);
    expect(p.y).toBeCloseTo(1, 6);
  });

  it("jumps instead of gliding across the room after a re-identification", () => {
    const m = new AvatarMotion(250, 2000, 0);
    m.update([av("a", 0, 0)], 0);
    m.update([av("a", 0.5, 0)], 250);
    m.frame(400);
    m.update([av("a", 9, 9)], 500);
    const f = m.frame(500);
    expect(f.avatars[0]).toMatchObject({ x: 9, y: 9 });
    expect(f.trails[0].points.every(([x, y]) => x === 9 && y === 9)).toBe(true);
  });

  it("fades people in and out and forgets them", () => {
    const m = new AvatarMotion(0, 0, 300);
    m.update([av("a", 1, 1), av("b", 2, 2, "employee")], 0);
    expect(m.frame(150).avatars.map((a) => a.opacity)).toEqual([0.5, 0.5]);
    m.update([av("b", 2, 2, "employee")], 1000);
    const f = m.frame(1150);
    expect(f.avatars.find((a) => a.id === "a")!.opacity).toBeCloseTo(0.5, 6);
    expect(f.avatars.find((a) => a.id === "b")!.opacity).toBe(1);
    m.frame(1400);
    expect(m.size).toBe(1);
    expect(m.busy(5000)).toBe(false);
  });

  it("leaves a fading trail behind moving people only", () => {
    const m = new AvatarMotion(250, 1000, 0);
    m.update([av("walker", 0, 0), av("sitter", 5, 5)], 0);
    for (let t = 0; t <= 1000; t += 100) {
      m.update([av("walker", t / 1000, 0), av("sitter", 5, 5)], t);
      m.frame(t);
    }
    const f = m.frame(1100);
    const walker = f.trails.find((t) => t.id === "walker")!;
    expect(walker.points.length).toBeGreaterThan(5);
    expect(walker.ages[walker.ages.length - 1]).toBe(0);
    expect(walker.ages[0]).toBeGreaterThan(0.5);
    expect(walker.ages[0]).toBeLessThanOrEqual(1);
    // the sitter never moved: one sample at most, and it fades away
    const sitter = f.trails.find((t) => t.id === "sitter");
    expect(sitter === undefined || sitter.points.length <= 2).toBe(true);
    expect(m.busy(1100)).toBe(true);
    m.update([av("walker", 1, 0), av("sitter", 5, 5)], 1200);
    for (let t = 1150; t <= 2500; t += 50) m.frame(t); // both stand still from ~1.25 s on
    expect(m.frame(2600).trails).toEqual([]);
    expect(m.busy(2600)).toBe(false);
  });

  it("jumps straight to new positions without smoothing", () => {
    const m = new AvatarMotion(0, 0, 0);
    m.update([av("a", 0, 0)], 0);
    m.update([av("a", 3, 1)], 100);
    expect(m.frame(100).avatars[0]).toMatchObject({ x: 3, y: 1, opacity: 1 });
  });
});
