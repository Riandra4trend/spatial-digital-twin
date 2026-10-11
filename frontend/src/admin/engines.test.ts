import { describe, expect, it } from "vitest";

import type { Capabilities, ModelInfo } from "../api/samples";
import { buildEngines, deviceLabel, isUsable, rawFlags } from "./engines";
import { jobDuration, jobKind } from "./JobsTab";

const MODELS: ModelInfo[] = [
  { id: "yolox-s", title: "Person detector (YOLOX-S)", purpose: "…", licence: "Apache-2.0", size_mb: 35.9, installed: false },
  { id: "yolox-tiny", title: "Fast person detector", purpose: "…", licence: "Apache-2.0", size_mb: 20.2, installed: false, optional: true },
  { id: "yunet", title: "Face detector (YuNet)", purpose: "…", licence: "MIT", size_mb: 0.2, installed: false },
  { id: "depth-anything-v2-small-metric-indoor", title: "Depth", purpose: "…", licence: "Apache-2.0", size_mb: 99.1, installed: false },
];

// What this dev machine reports today (CPU only, no COLMAP), plus the keys B2a adds.
const CPU: Capabilities = {
  torch_device: null, mapanything: false, mapanything_checkpoint: "facebook/map-anything-apache", rfdetr: false, person_detector_onnx: false,
  face_detector_onnx: false, gsplat: false, depth_anything: false, colmap: false, glomap: false, open3d: true, skimage: true, ortools: true,
  sfm_cpu: true, mono_depth: false, person_detector: null, onnxruntime: true,
};

const byId = (caps: Capabilities | null, models: ModelInfo[] | null) => Object.fromEntries(buildEngines(caps, models).map((e) => [e.id, e]));

describe("buildEngines", () => {
  it("lists the seven engines in a stable order", () => {
    expect(buildEngines(CPU, MODELS).map((e) => e.id)).toEqual(
      ["mapanything", "colmap", "sfm_cpu", "depth_fusion", "person_detector", "face_blur", "mono_depth"]);
  });

  it("describes a CPU-only server with nothing downloaded", () => {
    const e = byId(CPU, MODELS);
    expect(e.mapanything.status).toBe("needs_gpu");
    expect(e.colmap.status).toBe("missing");
    expect(e.colmap.hint).toMatch(/PATH/);
    expect(e.sfm_cpu.status).toBe("builtin");
    expect(e.depth_fusion.status).toBe("builtin");
    expect(e.person_detector).toMatchObject({ status: "missing", modelId: "yolox-s", sizeMb: 35.9, alt: { id: "yolox-tiny", sizeMb: 20.2 } });
    expect(e.face_blur).toMatchObject({ status: "missing", modelId: "yunet", licence: "MIT" });
    expect(e.face_blur.hint).toMatch(/stay hidden/);
    expect(e.mono_depth).toMatchObject({ status: "missing", modelId: "depth-anything-v2-small-metric-indoor" });
  });

  it("marks installed models ready and drops their download", () => {
    const models = MODELS.map((m) => ({ ...m, installed: m.id !== "yunet" }));
    const e = byId({ ...CPU, person_detector: "yolox-s", mono_depth: true }, models);
    expect(e.person_detector).toMatchObject({ status: "ready", detail: "yolox-s", modelId: null, alt: null });
    expect(e.mono_depth).toMatchObject({ status: "ready", modelId: null });
    expect(e.face_blur.hint).toMatch(/top of each person box/);
  });

  it("asks for onnxruntime when the depth model is there but cannot run", () => {
    const models = MODELS.map((m) => (m.id.startsWith("depth") ? { ...m, installed: true } : m));
    const e = byId({ ...CPU, mono_depth: false, onnxruntime: false }, models);
    expect(e.mono_depth).toMatchObject({ status: "needs_runtime", modelId: null });
    expect(e.mono_depth.hint).toMatch(/onnxruntime/);
  });

  it("copes with older servers: no model list and no new capability keys", () => {
    const e = byId({ torch_device: "cuda", mapanything: true, mapanything_checkpoint: "facebook/map-anything-apache", colmap: true, glomap: true, face_detector_onnx: true }, null);
    expect(e.mapanything).toMatchObject({ status: "ready", detail: "facebook/map-anything-apache" });
    expect(e.colmap).toMatchObject({ status: "ready", detail: "with GLOMAP" });
    expect(e.sfm_cpu.status).toBe("unknown");
    expect(e.person_detector).toMatchObject({ status: "missing", modelId: null });
    expect(e.face_blur.status).toBe("ready");
    const none = byId(null, null);
    expect(none.mapanything.status).toBe("needs_gpu");
  });

  it("says when a GPU is there but MapAnything is not installed", () => {
    expect(byId({ ...CPU, torch_device: "cuda" }, MODELS).mapanything).toMatchObject({ status: "missing", detail: "PyTorch · cuda" });
  });

  it("knows which statuses count as usable", () => {
    expect(isUsable("ready") && isUsable("builtin")).toBe(true);
    expect(isUsable("missing") || isUsable("needs_gpu") || isUsable("needs_runtime") || isUsable("unknown")).toBe(false);
  });
});

describe("model download jobs", () => {
  it("resumes a running download and reports the last failure", () => {
    const running = MODELS.map((m) => (m.id === "yolox-s" ? { ...m, job_id: "j-run", job_status: "running", progress: 0.4 } : m));
    expect(byId(CPU, running).person_detector).toMatchObject({ activeJobId: "j-run", lastError: null });
    const failed = MODELS.map((m) => (m.id === "yunet" ? { ...m, job_id: "j-bad", job_status: "failed", error: "RuntimeError: checksum mismatch" } : m));
    expect(byId(CPU, failed).face_blur).toMatchObject({ activeJobId: null, lastError: "RuntimeError: checksum mismatch" });
    const done = MODELS.map((m) => (m.id === "yunet" ? { ...m, installed: true, job_id: "j-ok", job_status: "done" } : m));
    expect(byId(CPU, done).face_blur).toMatchObject({ status: "ready", activeJobId: null, lastError: null });
    expect(byId(CPU, MODELS).colmap).toMatchObject({ activeJobId: null, lastError: null });
  });
});

describe("engine room helpers", () => {
  it("labels the compute device", () => {
    expect(deviceLabel(CPU)).toBe("Running on CPU");
    expect(deviceLabel({ torch_device: "cuda" })).toBe("NVIDIA GPU (CUDA)");
    expect(deviceLabel(null)).toBe("Running on CPU");
  });

  it("lists raw flags sorted, with readable values", () => {
    expect(rawFlags({ b: true, a: null, c: "x", d: { k: 1 } })).toEqual([["a", "none"], ["b", "true"], ["c", "x"], ["d", '{"k":1}']]);
    expect(rawFlags(null)).toEqual([]);
  });
});

describe("jobs table helpers", () => {
  it("names job kinds", () => {
    expect(jobKind("samples.load").label).toBe("Sample load");
    expect(jobKind("models.download").label).toBe("Model download");
    expect(jobKind("brand.new_kind").label).toBe("brand new kind");
  });

  it("measures job run time (UTC timestamps without a zone)", () => {
    expect(jobDuration({ started_at: "2026-10-06T10:00:00", finished_at: "2026-10-06T10:01:30" })).toBe(90);
    expect(jobDuration({ started_at: null, finished_at: null })).toBeNull();
    const now = Date.parse("2026-10-06T10:00:10Z");
    expect(jobDuration({ started_at: "2026-10-06T10:00:00", finished_at: null }, now)).toBe(10);
  });
});
