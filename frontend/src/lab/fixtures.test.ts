import { PLYLoader } from "three/examples/jsm/loaders/PLYLoader.js";
import { describe, expect, it } from "vitest";

import { LAB_STAGE_NAMES, type TrajectoryData } from "../api/lab";
import { isLabMockState, LAB_MOCK_STATES, labFixture, mockCloud } from "./fixtures";
import { plyBytes } from "./ply";

const NOW = Date.parse("2026-10-07T10:00:00Z");

function decodeDataUrl(url: string): string {
  const comma = url.indexOf(",");
  const meta = url.slice(5, comma);
  const body = url.slice(comma + 1);
  return meta.endsWith(";base64") ? atob(body) : decodeURIComponent(body);
}

describe("Lab fixtures", () => {
  it("answer in the GET /scans/{id}/lab shape for every state", () => {
    for (const state of LAB_MOCK_STATES) {
      const lab = labFixture(state, { now: NOW });
      expect(lab.stages.map((s) => s.name)).toEqual([...LAB_STAGE_NAMES]);
      expect(lab.scan.id).toBe(`mock-${state}`);
      expect(lab.capabilities).toHaveProperty("sfm_cpu");
      for (const s of lab.stages) {
        expect(s.title).toBeTruthy();
        for (const a of s.artifacts) {
          expect(a.url, `${s.name}/${a.key}`).toMatch(/^data:/);
          expect(a.key).toMatch(new RegExp(`^scans/mock-${state}/lab/${s.name}/[\\w.-]+$`));
        }
      }
    }
    expect(isLabMockState("works")).toBe(true);
    expect(isLabMockState("nope")).toBe(false);
  });

  it("covers works, partial, failed and processing honestly", () => {
    const works = labFixture("works", { now: NOW });
    expect(works.verdict?.level).toBe("works");
    expect(works.verdict!.score).toBeGreaterThanOrEqual(75);
    expect(works.scan.status).toBe("review");
    expect(works.twin_id).toBeTruthy();
    expect(works.stages.every((s) => s.status === "done")).toBe(true);
    expect(works.scan.quality.ground_truth.ate_rmse_m).toBeCloseTo(0.068);

    const partial = labFixture("partial", { now: NOW });
    expect(partial.verdict?.level).toBe("partial");
    expect(partial.verdict!.score).toBeLessThan(75);

    const failed = labFixture("failed", { now: NOW });
    expect(failed.verdict?.level).toBe("failed");
    expect(failed.scan.status).toBe("failed");
    expect(failed.twin_id).toBeNull();
    expect(failed.stages.map((s) => s.status)).toEqual(["done", "done", "done", "failed", "skipped", "skipped", "skipped", "skipped", "skipped", "skipped"]);

    const processing = labFixture("processing", { now: NOW });
    expect(processing.verdict).toBeNull();
    expect(processing.scan.status).toBe("processing");
    expect(processing.stages.filter((s) => s.status === "running").map((s) => s.name)).toEqual(["fusion"]);
    expect(processing.stages.find((s) => s.status === "running")!.artifacts).toHaveLength(0);
    expect(processing.job?.progress).toBeGreaterThan(0.55);
    expect(processing.job?.progress).toBeLessThan(0.64);
  });

  it("can play a run from the first stage to the verdict", () => {
    for (let step = 0; step < 10; step++) {
      const lab = labFixture("processing", { now: NOW, step });
      expect(lab.stages.filter((s) => s.status === "done")).toHaveLength(step);
      expect(lab.stages[step].status).toBe("running");
      expect(Date.parse(lab.stages[step].started_at!)).toBeLessThanOrEqual(NOW);
    }
    const done = labFixture("processing", { now: NOW, step: 10 });
    expect(done.verdict?.level).toBe("works");
    expect(done.job).toBeNull();
  });

  it("inlines JSON artifacts that match their index entries", () => {
    const lab = labFixture("works", { now: NOW });
    const traj = lab.stages.find((s) => s.name === "reconstruction")!.artifacts.find((a) => a.kind === "trajectory")!;
    const data = JSON.parse(decodeDataUrl(traj.url!)) as TrajectoryData;
    expect(data.cameras).toHaveLength(traj.count!);
    expect(data.frame).toBe("plan");
    const chart = JSON.parse(decodeDataUrl(lab.stages.find((s) => s.name === "scale")!.artifacts.find((a) => a.kind === "chart")!.url!));
    expect(chart.type).toBe("histogram");
    expect(Math.max(...chart.values)).toBeGreaterThan(10_000);
  });

  it("ships a point cloud that three's PLYLoader reads", () => {
    const cloud = mockCloud();
    const bin = decodeDataUrl(cloud.url);
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    const geometry = new PLYLoader().parse(bytes.buffer);
    expect(geometry.getAttribute("position").count).toBe(cloud.count);
    expect(geometry.getAttribute("color").count).toBe(cloud.count);
    geometry.computeBoundingBox();
    const box = geometry.boundingBox!;
    expect(box.min.z).toBeGreaterThan(-0.1); // z up, floor at 0
    expect(box.max.z).toBeLessThan(2.8);
  });

  it("writes binary PLY like the backend", () => {
    const bytes = plyBytes({ positions: [1, 2, 3, -1.5, 0, 2.25], colors: [255, 0, 10, 300, -4, 128.4] });
    const text = new TextDecoder().decode(bytes.slice(0, 200));
    expect(text).toContain("format binary_little_endian 1.0\nelement vertex 2\n");
    const geometry = new PLYLoader().parse(bytes.buffer as ArrayBuffer);
    expect(Array.from(geometry.getAttribute("position").array)).toEqual([1, 2, 3, -1.5, 0, 2.25]);
    expect(geometry.getAttribute("color").count).toBe(2);
  });
});
