import { describe, expect, it } from "vitest";

import type { SampleInfo } from "../api/samples";
import type { Job } from "../api/types";
import { friendlyJobError, isJobFinished, jobProgressText } from "./jobs";
import { fmtLicence, fmtSizeMb, isRecommended, isScanSample, orderSamples, phaseBadge, sampleScanInfo, sampleState, scanProgress, toDownloadMb } from "./model";

const sample = (over: Partial<SampleInfo> = {}): SampleInfo => ({
  id: "tum-office-video", title: "Office room — plain walkthrough video", kind: "video", description: "…", status: "not_fetched",
  progress: null, job_id: null, space_id: null, scan_id: null, licence: "CC-BY-4.0", attribution: "TUM", size_mb: 14.1,
  source_url: "https://example.org", ...over,
});

const job = (over: Partial<Job> = {}): Job => ({
  id: "j1", kind: "samples.load", status: "running", progress: 0.4, stage: "download", message: null, error: null, result: null,
  created_at: "2026-10-06T10:00:00", started_at: "2026-10-06T10:00:01", finished_at: null, ...over,
});

describe("orderSamples", () => {
  it("puts the recommended scan first, then scans, then camera clips, keeping server order otherwise", () => {
    const ids = orderSamples([
      { id: "cctv-intel-studio", kind: "cctv" },
      { id: "tum-office-video", kind: "video" },
      { id: "cctv-tum-office", kind: "cctv" },
      { id: "tum-office-rgbd", kind: "rgbd_scan" },
      { id: "tum-office-photos", kind: "photos" },
    ]).map((s) => s.id);
    expect(ids).toEqual(["tum-office-rgbd", "tum-office-video", "tum-office-photos", "cctv-intel-studio", "cctv-tum-office"]);
  });

  it("knows which kinds become scans", () => {
    expect(isScanSample({ kind: "rgbd_scan" })).toBe(true);
    expect(isScanSample({ kind: "photos" })).toBe(true);
    expect(isScanSample({ kind: "cctv" })).toBe(false);
  });
});

describe("formatting", () => {
  it("formats download sizes", () => {
    expect(fmtSizeMb(782.4)).toBe("782 MB");
    expect(fmtSizeMb(14.1)).toBe("14 MB");
    expect(fmtSizeMb(0.23)).toBe("<1 MB");
    expect(fmtSizeMb(1250)).toBe("1.3 GB");
    expect(fmtSizeMb(0)).toBe("No download");
    expect(fmtSizeMb(null)).toBe("No download");
  });

  it("writes Creative Commons licences the readable way", () => {
    expect(fmtLicence("CC-BY-4.0")).toBe("CC BY 4.0");
    expect(fmtLicence("Apache-2.0")).toBe("Apache-2.0");
    expect(fmtLicence("")).toBe("Licence unknown");
  });
});

describe("sampleState", () => {
  it("follows the list when no job is watched", () => {
    expect(sampleState(sample()).phase).toBe("idle");
    expect(sampleState(sample({ status: "fetched" })).phase).toBe("fetched");
    expect(sampleState(sample({ status: "loading", progress: 0.3 }))).toMatchObject({ phase: "loading", progress: 0.3 });
    expect(sampleState(sample({ status: "loaded", space_id: "s1", scan_id: "c1" }))).toMatchObject({ phase: "loaded", spaceId: "s1", scanId: "c1" });
    expect(sampleState(sample({ status: "failed", error: "RuntimeError: checksum mismatch\nTraceback…" }))).toMatchObject({ phase: "failed", error: "Checksum mismatch" });
  });

  it("prefers the fresher job", () => {
    expect(sampleState(sample(), job({ status: "queued", progress: 0 }))).toMatchObject({ phase: "loading", progress: null, message: "Waiting for a free worker…" });
    expect(sampleState(sample(), job({ message: "downloading 4 of 14 MB" }))).toMatchObject({ phase: "loading", progress: 0.4, message: "Downloading 4 of 14 MB" });
    expect(sampleState(sample(), job({ status: "done", progress: 1, result: { space_id: "s9", scan_id: "c9" } })))
      .toMatchObject({ phase: "loaded", spaceId: "s9", scanId: "c9" });
    expect(sampleState(sample({ space_id: "s1" }), job({ status: "done", result: null }))).toMatchObject({ phase: "loaded", spaceId: "s1" });
    expect(sampleState(sample(), job({ status: "failed", error: "ConnectError: [Errno 11001] getaddrinfo failed" })))
      .toMatchObject({ phase: "failed", error: "[Errno 11001] getaddrinfo failed" });
  });

  it("returns to the list state after a cancel", () => {
    expect(sampleState(sample({ status: "fetched" }), job({ status: "cancelled" })).phase).toBe("fetched");
    expect(sampleState(sample({ status: "loading" }), job({ status: "cancelled" })).phase).toBe("idle");
  });

  it("labels each phase", () => {
    expect(phaseBadge("idle")).toEqual(["not_fetched", "Not downloaded"]);
    expect(phaseBadge("loaded")).toEqual(["loaded", "Loaded"]);
  });
});

describe("scanProgress", () => {
  it("describes the scan a sample created", () => {
    expect(scanProgress(null)).toBeNull();
    expect(scanProgress({ status: "processing", progress: 0.42 })).toEqual({ tone: "busy", label: "Processing · 42 %", progress: 0.42 });
    expect(scanProgress({ status: "queued", progress: 0 })?.label).toBe("Waiting to process");
    expect(scanProgress({ status: "review", progress: 1, lab_verdict: { level: "works", score: 86.4 } })?.label).toBe("Twin ready · works · 86/100");
    expect(scanProgress({ status: "review", progress: 1, lab_verdict: { level: "partial" } })).toMatchObject({ tone: "warn" });
    expect(scanProgress({ status: "failed", progress: 0.3 })).toMatchObject({ tone: "err" });
    expect(scanProgress({ status: "review", progress: 1 })?.label).toBe("Twin ready");
  });
});

describe("job helpers", () => {
  it("knows finished statuses", () => {
    expect(["done", "failed", "cancelled"].every(isJobFinished)).toBe(true);
    expect(["queued", "running", "", null, undefined].some(isJobFinished)).toBe(false);
  });

  it("makes job errors readable", () => {
    expect(friendlyJobError("RuntimeError: download failed\nTraceback (most recent call last):\n  File …")).toBe("Download failed");
    expect(friendlyJobError("app.pipeline.bundle.PipelineError: 3D reconstruction failed")).toBe("3D reconstruction failed");
    expect(friendlyJobError("JobCancelled: stop")).toBe("Stop");
    expect(friendlyJobError("Download failed: 404 Not Found")).toBe("Download failed: 404 Not Found");
    expect(friendlyJobError("\n\n")).toBeNull();
    expect(friendlyJobError(null)).toBeNull();
  });

  it("describes a running job", () => {
    expect(jobProgressText(null)).toBe("Starting…");
    expect(jobProgressText({ status: "queued", stage: null, message: null })).toBe("Waiting for a free worker…");
    expect(jobProgressText({ status: "running", stage: "converting", message: null })).toBe("Converting");
    expect(jobProgressText({ status: "running", stage: null, message: "" })).toBe("Working…");
  });
});

describe("server extras (B4 contract)", () => {
  it("prefers the server's recommended flag and falls back to the RGB-D scan", () => {
    expect(isRecommended({ id: "tum-office-video", recommended: true })).toBe(true);
    expect(isRecommended({ id: "tum-office-rgbd", recommended: false })).toBe(false);
    expect(isRecommended({ id: "tum-office-rgbd" })).toBe(true);
    expect(orderSamples([{ id: "a", kind: "cctv" }, { id: "b", kind: "video", recommended: true }]).map((s) => s.id)).toEqual(["b", "a"]);
  });

  it("knows what is left to download", () => {
    expect(toDownloadMb({ size_mb: 782.4, download_mb: 0 })).toBe(0);
    expect(toDownloadMb({ size_mb: 782.4, download_mb: 120 })).toBe(120);
    expect(toDownloadMb({ size_mb: 14.1 })).toBe(14.1);
  });

  it("shows the running load's stage and message from the list", () => {
    expect(sampleState(sample({ status: "loading", progress: 0.5, stage: "prepare", message: null })).message).toBe("Prepare");
    expect(sampleState(sample({ status: "loading", progress: 0.5, stage: "download", message: "downloading 80 of 782 MB" })).message).toBe("Downloading 80 of 782 MB");
  });

  it("reads the scan line from the list until the scan itself is polled", () => {
    expect(sampleScanInfo({ scan_status: "processing", lab_verdict: null }, null)).toEqual({ tone: "busy", label: "Processing…", progress: null });
    expect(sampleScanInfo({ scan_status: "review", lab_verdict: "works" }, null)?.label).toBe("Twin ready · works");
    expect(sampleScanInfo({ scan_status: null, lab_verdict: null }, null)).toBeNull();
    expect(sampleScanInfo({ scan_status: "queued" }, { status: "processing", progress: 0.5 })?.label).toBe("Processing · 50 %");
  });
});
