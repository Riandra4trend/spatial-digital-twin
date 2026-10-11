import { describe, expect, it } from "vitest";

import { methodById, CAPTURE_METHODS } from "./methods";
import { fileKey, photoAdvice, photoSizeProblem, sortingMessage, sortPhotos } from "./photos";
import { RateMeter } from "./rate";
import { fmtClock, magnitude, MotionMeter, pickRecorderMime, recordingGuidance } from "./recording";

const file = (name: string, size = 10, type = "image/jpeg", lastModified = 1) => new File([new Uint8Array(size)], name, { type, lastModified });

describe("sortPhotos", () => {
  it("keeps usable photos in order and explains the rest", () => {
    const a = file("a.jpg");
    const s = sortPhotos([a, file("b.png", 5, "image/png"), file("IMG_1.HEIC", 5, "image/heic"), file("notes.txt", 5, "text/plain"), file("empty.jpg", 0), a]);
    expect(s.accepted.map((f) => f.name)).toEqual(["a.jpg", "b.png"]);
    expect(s.heic).toHaveLength(1);
    expect(s.unsupported.map((f) => f.name)).toEqual(["notes.txt", "empty.jpg"]);
    expect(s.duplicates).toBe(1);
    expect(sortingMessage(s)).toBe("1 HEIC photo skipped — export them as JPEG first; 2 files aren't a JPEG, PNG or WebP photo; 1 photo was already in the set.");
  });

  it("skips photos already in the set and respects the 600-photo limit", () => {
    const old = file("old.jpg");
    const s = sortPhotos([old, file("new.jpg", 11)], [fileKey(old)], 599);
    expect(s.accepted.map((f) => f.name)).toEqual(["new.jpg"]);
    expect(s.duplicates).toBe(1);
    const full = sortPhotos([file("x.jpg", 12), file("y.jpg", 13)], [], 600);
    expect(full.accepted).toEqual([]);
    expect(full.overLimit).toBe(2);
    expect(sortingMessage(full)).toMatch(/at most 600/);
    expect(sortingMessage(sortPhotos([file("ok.jpg")]))).toBeNull();
  });
});

describe("photo checks and advice", () => {
  it("flags sizes the API refuses", () => {
    expect(photoSizeProblem(640, 480)).toBeNull();
    expect(photoSizeProblem(479, 1000)).toMatch(/Too small \(479×1000\)/);
    expect(photoSizeProblem(10000, 7000)).toMatch(/Too large \(70 MP\)/);
    expect(photoSizeProblem(0, 0)).toBeNull();
  });

  it("coaches towards 20–60 overlapping photos", () => {
    expect(photoAdvice(0)).toBeNull();
    expect(photoAdvice(1)?.title).toMatch(/single-view/);
    expect(photoAdvice(5)?.tone).toBe("warn");
    expect(photoAdvice(12)?.tone).toBe("holo");
    expect(photoAdvice(38)?.tone).toBe("ok");
    expect(photoAdvice(200)?.title).toBe("Lots of photos");
    expect(photoAdvice(601)?.tone).toBe("err");
  });
});

describe("recording helpers", () => {
  it("prefers VP8 WebM, then falls back to what the browser records", () => {
    expect(pickRecorderMime(() => true)).toBe("video/webm;codecs=vp8");
    expect(pickRecorderMime((t) => t === "video/mp4")).toBe("video/mp4");
    expect(pickRecorderMime((t) => t.startsWith("video/webm;codecs=vp9"))).toBe("video/webm;codecs=vp9");
    expect(pickRecorderMime(() => false)).toBeNull();
    expect(pickRecorderMime(() => { throw new Error("nope"); })).toBeNull();
  });

  it("formats a recording clock", () => {
    expect(fmtClock(0)).toBe("0:00");
    expect(fmtClock(7.9)).toBe("0:07");
    expect(fmtClock(65)).toBe("1:05");
    expect(fmtClock(-3)).toBe("0:00");
  });

  it("measures motion and guides the pace", () => {
    const m = new MotionMeter(400);
    expect(m.level()).toBe("unknown");
    for (let t = 0; t < 2000; t += 50) m.push({ rotationRate: 20, acceleration: 0.6, t });
    expect(m.level()).toBe("calm");
    for (let t = 2000; t < 3500; t += 50) m.push({ rotationRate: 140, acceleration: 0.8, t });
    expect(m.level()).toBe("fast");
    for (let t = 3500; t < 6000; t += 50) m.push({ rotationRate: 50, acceleration: null, t });
    expect(m.level()).toBe("brisk");

    expect(recordingGuidance(10, "fast")).toEqual({ tone: "warn", text: "Slow down — turn gently" });
    expect(recordingGuidance(1, "calm").text).toMatch(/Start in a corner/);
    expect(recordingGuidance(12, "unknown").text).toBe("Keep going — 8 s to a good scan");
    expect(recordingGuidance(25, "calm").tone).toBe("ok");
    expect(recordingGuidance(300, "calm").text).toMatch(/plenty/);
  });

  it("computes vector magnitudes from DeviceMotion fields", () => {
    expect(magnitude({ alpha: 3, beta: 4, gamma: null })).toBe(5);
    expect(magnitude({ x: 1, y: 2, z: 2 })).toBe(3);
    expect(magnitude({ alpha: null })).toBeNull();
    expect(magnitude(null)).toBeNull();
  });
});

describe("RateMeter", () => {
  it("smooths the upload speed and estimates the time left", () => {
    const r = new RateMeter(2000);
    expect(r.rate()).toBeNull();
    expect(r.eta(1000)).toBeNull();
    r.push(0, 0);
    r.push(1_000_000, 1000);
    expect(r.rate()).toBeCloseTo(1_000_000);
    r.push(3_000_000, 2000);
    expect(r.rate()!).toBeGreaterThan(1_000_000);
    expect(r.rate()!).toBeLessThan(2_000_000);
    expect(r.eta(0)).toBe(0);
    expect(r.eta(r.rate()! * 10)).toBeCloseTo(10);
    r.push(100, 3000); // restarted from a lower count: ignored
    expect(r.rate()!).toBeGreaterThan(1_000_000);
  });
});

describe("capture methods", () => {
  it("lists the six ways to capture in the spec's order", () => {
    expect(CAPTURE_METHODS.map((m) => m.id)).toEqual(["photos", "video", "record", "shoot", "app", "samples"]);
    expect(methodById("photos")?.best).toBe("Quick & easy · 20–60 photos");
    expect(methodById("app")?.best).toBe("Best accuracy · AR + LiDAR");
    expect(methodById("nope")).toBeUndefined();
  });
});
