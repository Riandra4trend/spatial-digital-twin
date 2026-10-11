import { describe, expect, it } from "vitest";

import type { LabArtifact, LabResponse, LabStage } from "../api/lab";
import type { Scan } from "../api/types";
import { labFixture } from "./fixtures";
import {
  artifactName, artifactUrl, buildReport, capabilityItems, captureTitle, classifyReasons, clock, currentStage,
  defaultExpanded, failureHeadline, findArtifact, fmtSize, formatMetrics, groundTruth, inputLine, isActive,
  labFromScan, labRevision, overallProgress, pollDelay, runSeconds, sampleInfo, stagePlaceholder, stageProgress,
  shortDuration, stepOf, timeBreakdown, waitingHeadline,
} from "./model";

const NOW = Date.parse("2026-10-07T10:00:00Z");
const fx = (s: "works" | "partial" | "failed" | "processing", step?: number) => labFixture(s, { now: NOW, step });
const stage = (lab: LabResponse, name: string) => lab.stages.find((s) => s.name === name)!;

describe("polling cadence", () => {
  it("polls fast while processing, slower after two minutes, and stops when done", () => {
    expect(pollDelay("processing", 0)).toBe(1500);
    expect(pollDelay("queued", 119_000)).toBe(1500);
    expect(pollDelay("processing", 120_000)).toBe(5000);
    expect(pollDelay("cancelling", 10_000)).toBe(1500);
    expect(pollDelay("uploading", 0)).toBe(5000);
    for (const s of ["review", "failed", "cancelled", null, undefined]) expect(pollDelay(s, 0)).toBeNull();
  });
});

describe("progress", () => {
  it("is complete once a verdict exists and follows the job while running", () => {
    expect(overallProgress(fx("works"))).toBe(1);
    expect(overallProgress(fx("failed"))).toBe(1);
    const running = fx("processing", 4);
    expect(isActive(running)).toBe(true);
    expect(overallProgress(running)).toBeCloseTo(running.job!.progress, 6);
    expect(currentStage(running)?.name).toBe("fusion");
    expect(stepOf(running)).toEqual({ index: 5, total: 10 });
    expect(waitingHeadline(running)).toBe("Building the 3D point cloud…");
  });

  it("maps the overall progress into a stage's own range (backend run.py ranges)", () => {
    expect(stageProgress("fusion", 0.55)).toBe(0);
    expect(stageProgress("fusion", 0.595)).toBeCloseTo(0.5, 6);
    expect(stageProgress("fusion", 0.9)).toBe(1);
    expect(stageProgress("ingest", -1)).toBe(0);
    expect(stageProgress("nope", 0.5)).toBe(0);
  });

  it("says what the run waits for", () => {
    const lab = fx("processing", 0);
    expect(waitingHeadline({ ...lab, scan: { ...lab.scan, status: "queued" } })).toMatch(/queue/i);
    expect(waitingHeadline({ ...lab, scan: { ...lab.scan, status: "uploading" } })).toMatch(/upload/i);
  });

  it("measures the run from its start to completion", () => {
    const lab = fx("works");
    const total = lab.stages.reduce((t, s) => t + (s.duration_s ?? 0), 0);
    // fixture timestamps are whole seconds, so allow one second of rounding
    expect(Math.abs((runSeconds(lab, NOW) ?? 0) - (total + 0.4))).toBeLessThan(1.01);
    const running = fx("processing", 4);
    expect(runSeconds(running, NOW)).toBeGreaterThan(30);
  });

  it("changes the revision when a stage settles (JSON artifacts are revalidated)", () => {
    expect(labRevision(fx("processing", 3))).not.toBe(labRevision(fx("processing", 4)));
    expect(labRevision(fx("works"))).toBe(labRevision(fx("works")));
  });
});

describe("stage cards", () => {
  const base: LabStage = { name: "fusion", title: "x", status: "done", started_at: null, duration_s: 1, summary: null, metrics: {}, verdict: null, notes: [], artifacts: [] };
  const art: LabArtifact = { kind: "image", key: "k", label: "l", width: 1, height: 1, count: null, url: "/x" };

  it("open by default when running, failed, or done with something to show", () => {
    expect(defaultExpanded({ ...base, status: "running" })).toBe(true);
    expect(defaultExpanded({ ...base, status: "failed" })).toBe(true);
    expect(defaultExpanded({ ...base, status: "done" })).toBe(false);
    expect(defaultExpanded({ ...base, status: "done", artifacts: [art] })).toBe(true);
    expect(defaultExpanded({ ...base, status: "skipped", notes: ["No person detector"] })).toBe(true);
    expect(defaultExpanded({ ...base, status: "pending", artifacts: [art] })).toBe(false);
  });

  it("explains pending and skipped stages", () => {
    const failed = fx("failed");
    expect(stagePlaceholder(stage(failed, "fusion"), failed.stages)).toMatch(/^Not reached/);
    expect(stagePlaceholder({ ...base, status: "skipped" }, [{ ...base, status: "skipped" }])).toMatch(/Not needed/);
    expect(stagePlaceholder(stage(fx("processing", 2), "objects"), [])).toMatch(/Furniture-shaped/);
    expect(stagePlaceholder(stage(failed, "ingest"), failed.stages)).toBeNull();
  });

  it("formats metric chips with labels and units", () => {
    const chips = formatMetrics(stage(fx("works"), "reconstruction"));
    const byKey = Object.fromEntries(chips.map((c) => [c.key, c]));
    expect(chips.length).toBeLessThanOrEqual(8);
    expect(byKey.method.value).toBe("SfM (OpenCV)");
    expect(byKey.registered).toEqual({ key: "registered", label: "Cameras placed", value: "36 of 38" });
    expect(byKey.reproj_rms_px.value).toBe("0.71 px");
    expect(byKey.match_inliers.value).toBe("412 of 506");
    expect(byKey.views).toBeUndefined(); // said by "Cameras placed"
    expect(byKey.world).toBeUndefined(); // internal
    expect(formatMetrics(stage(fx("works"), "masking")).find((c) => c.key === "frames_with_people")?.value).toBe("2 of 36");
    expect(formatMetrics(stage(fx("works"), "scale")).map((c) => c.value)).toEqual(["camera height", "×1.040", "1.38 m", "2.62 m"]);
    expect(formatMetrics(stage(fx("partial"), "ingest")).find((c) => c.key === "width")?.value).toBe("1280×720");
    expect(formatMetrics(stage(fx("works"), "review")).find((c) => c.key === "warnings")?.value).toBe("2");
  });

  it("falls back to humanised keys for metrics it does not know", () => {
    const chips = formatMetrics({ name: "objects", metrics: { objects: 2, new_thing_count: 7, nested: { a: 1 }, label_text: "hi_there" } });
    expect(chips).toContainEqual({ key: "new_thing_count", label: "New thing count", value: "7" });
    expect(chips).toContainEqual({ key: "label_text", label: "Label text", value: "hi there" });
    expect(chips.find((c) => c.key === "nested")).toBeUndefined();
    expect(formatMetrics({ name: "objects", metrics: Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`m${i}`, i])) }, 5)).toHaveLength(5);
  });

  it("splits the time between stages", () => {
    const rows = timeBreakdown(fx("works"), NOW);
    expect(rows).toHaveLength(10);
    expect(rows.reduce((t, r) => t + r.share, 0)).toBeCloseTo(1, 6);
    expect(rows.find((r) => r.name === "reconstruction")?.short).toBe("Camera positions");
    const running = timeBreakdown(fx("processing", 4), NOW);
    expect(running.at(-1)).toMatchObject({ name: "fusion", status: "running" });
  });
});

describe("verdict wording", () => {
  it("marks quality warnings among the reasons and drops the ground truth shown separately", () => {
    const lab = fx("works");
    const lines = classifyReasons(lab.verdict!, lab.stages, true);
    expect(lines.find((l) => /scale is estimated/.test(l.text))?.tone).toBe("warn");
    expect(lines.find((l) => /traced from the walls/.test(l.text))?.tone).toBe("ok");
    expect(lines.some((l) => /ground truth/.test(l.text))).toBe(false);
    expect(classifyReasons(lab.verdict!, lab.stages, false).some((l) => /ground truth/.test(l.text))).toBe(true);
    const partial = fx("partial");
    expect(classifyReasons(partial.verdict!, partial.stages).find((l) => /partial evidence/.test(l.text))?.tone).toBe("warn");
    const failed = fx("failed");
    expect(classifyReasons(failed.verdict!, failed.stages).map((l) => l.tone)).toEqual(["info", "err", "err"]);
  });

  it("states the ground-truth check of real samples", () => {
    expect(groundTruth(fx("works"))).toEqual({
      headline: "Camera path within 6.8 cm of motion-capture ground truth",
      detail: "median 5.2 cm · scale off by 3.4 % · 36 frames compared",
    });
    expect(groundTruth(fx("partial"))).toBeNull();
  });

  it("puts failures in the Lab's voice without mangling names", () => {
    expect(failureHeadline("Not enough overlap between photos")).toBe("Hmm — not enough overlap between photos");
    expect(failureHeadline("COLMAP failed on 3 images")).toBe("Hmm — COLMAP failed on 3 images");
    expect(failureHeadline("SfM could not start")).toBe("Hmm — SfM could not start");
    expect(failureHeadline("Hmm — already said")).toBe("Hmm — already said");
  });

  it("lists the engine that ran", () => {
    expect(capabilityItems(fx("works")).map((c) => c.text)).toEqual([
      "Running on CPU", "SfM (OpenCV)", "people blurred by YOLOX + YuNet", "single-photo depth ready",
    ]);
    const partial = capabilityItems(fx("partial"));
    expect(partial.find((c) => c.key === "privacy")?.text).toBe("faces blurred by YuNet");
    const none = capabilityItems({ ...fx("failed"), capabilities: { sfm_cpu: true, mono_depth: false, person_detector: null, face_blur: false } });
    expect(none.map((c) => c.text)).toEqual(["CPU structure-from-motion ready", "no person or face models: previews hidden"]);
  });
});

describe("capture description", () => {
  it("titles the capture by kind", () => {
    expect(captureTitle(fx("works").input)).toBe("38 photos");
    expect(captureTitle(fx("partial").input)).toBe("Walkthrough video · 0:48");
    expect(captureTitle(fx("processing").input)).toBe("AR capture · LiDAR");
    expect(captureTitle({ kind: "photo_set", files: [{ name: "photo_0001.jpg", size: 1 }] })).toBe("1 photo");
    expect(captureTitle(null, "video_upload")).toBe("Walkthrough video");
    expect(captureTitle(null, "some_new_kind")).toBe("Some new kind");
  });

  it("summarises the input and sample attribution", () => {
    expect(inputLine(fx("works").input)).toBe("640×480 · 3.7 MB");
    expect(inputLine(fx("partial").input)).toBe("1280×720 · 30 fps · 84.2 MB");
    expect(sampleInfo(fx("works").input)).toMatchObject({ title: "TUM office — 38 photos of a real room", licence: "CC BY 4.0" });
    expect(sampleInfo({ kind: "x", files: [], sample: "tum-office" })).toEqual({ title: "tum-office", licence: null, attribution: null, url: null });
    expect(sampleInfo(fx("partial").input)).toBeNull();
  });

  it("formats sizes and clocks", () => {
    expect(fmtSize(5_242_095)).toBe("5.2 MB");
    expect(fmtSize(999)).toBe("999 B");
    expect(fmtSize(12_400)).toBe("12 kB");
    expect(fmtSize(2_500_000_000)).toBe("2.50 GB");
    expect(fmtSize(null)).toBe("–");
    expect(clock(48)).toBe("0:48");
    expect(clock(3909)).toBe("1:05:09");
  });
});

describe("artifacts", () => {
  const a: LabArtifact = { kind: "points", key: "scans/s/lab/fusion/cloud.ply", label: "Point cloud", width: null, height: null, count: 120, url: "/api/v1/files/scans/s/lab/fusion/cloud.ply?exp=1&sig=abc", frame: "plan" };

  it("versions our own signed URLs by run and content, and leaves other URLs alone", () => {
    expect(artifactUrl(a, "job1")).toBe("/api/v1/files/scans/s/lab/fusion/cloud.ply?exp=1&sig=abc&v=job1-plan-120");
    expect(artifactUrl({ ...a, frame: "upright" }, "job1")).not.toBe(artifactUrl(a, "job1"));
    expect(artifactUrl(a, "job2")).not.toBe(artifactUrl(a, "job1"));
    expect(artifactUrl({ ...a, url: "/f/x" }, "")).toBe("/f/x?v=-plan-120");
    expect(artifactUrl({ ...a, url: "https://bucket.s3/x?X-Amz-Signature=1" }, "job1")).toBe("https://bucket.s3/x?X-Amz-Signature=1");
    expect(artifactUrl({ ...a, url: "data:application/json,{}" }, "job1")).toBe("data:application/json,{}");
    expect(artifactUrl({ ...a, url: undefined }, "job1")).toBeNull();
  });

  it("finds artifacts by stage, kind and file name", () => {
    const lab = fx("works");
    expect(artifactName(a)).toBe("cloud");
    expect(findArtifact(lab.stages, "scale", "json", "facts")?.label).toBe("Scale facts");
    expect(findArtifact(lab.stages, "structure", "plan")?.kind).toBe("plan");
    expect(findArtifact(lab.stages, "assets", "points")).toBeNull();
  });
});

describe("report", () => {
  it("contains every stage and no signed URLs", () => {
    const lab = fx("works");
    const report = buildReport(lab, new Date(NOW));
    expect(report.stages).toHaveLength(10);
    expect(report.verdict?.level).toBe("works");
    expect(report.ground_truth).toMatchObject({ ate_rmse_m: 0.068 });
    expect(report.generated_at).toBe("2026-10-07T10:00:00.000Z");
    const text = JSON.stringify(report);
    expect(text).not.toMatch(/"url"/);
    expect(text).not.toMatch(/data:image/);
  });
});

describe("fallback for servers without the Lab", () => {
  const scan = (over: Partial<Scan>): Scan => ({
    id: "s1", space_id: "sp", twin_id: null, kind: "video_upload", status: "processing", stage: "fusion", progress: 0.6,
    quality: {}, error: null, level_id: "L0", scale_reference: null, created_at: "2026-10-07T09:00:00", completed_at: null,
    data_deleted_at: null, ...over,
  });

  it("derives stage states from the scan", () => {
    const running = labFromScan(scan({}));
    expect(running.stages.map((s) => s.status)).toEqual(["done", "done", "done", "done", "running", "pending", "pending", "pending", "pending", "pending"]);
    expect(running.stages[4].title).toBe("Building the 3D point cloud");
    expect(running.verdict).toBeNull();

    const failed = labFromScan(scan({ status: "failed", stage: "reconstruction", error: "Not enough overlap" }));
    expect(failed.stages.map((s) => s.status)).toEqual(["done", "done", "done", "failed", "skipped", "skipped", "skipped", "skipped", "skipped", "skipped"]);
    expect(failed.verdict).toMatchObject({ level: "failed", headline: "Not enough overlap" });

    const done = labFromScan(scan({ status: "review", stage: "review", twin_id: "t1" }));
    expect(done.stages.every((s) => s.status === "done")).toBe(true);
    expect(done.twin_id).toBe("t1");
  });
});

describe("shortDuration", () => {
  it("keeps short runs readable and compacts long ones for the side rail", () => {
    expect(shortDuration(4.25)).toBe("4.3 s");
    expect(shortDuration(48)).toBe("48 s");
    expect(shortDuration(196)).toBe("3m 16s");
    expect(shortDuration(65)).toBe("1m 05s");
    expect(shortDuration(3900)).toBe("1h 05m");
    expect(shortDuration(null)).toBe("–");
    expect(shortDuration(-1)).toBe("–");
  });
});
