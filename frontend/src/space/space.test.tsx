import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { Option, Scan, SpaceSummary, Twin } from "../api/types";
import { phoneApiBase } from "../capture/AppPanel";
import { parseHints } from "../capture/hints";
import { videoProblem } from "../capture/VideoUploadForm";
import { useAuth } from "../store/auth";
import { CaptureList } from "./CaptureList";
import { captureState, captureTitle, isActiveScan } from "./captures";
import { GettingStarted } from "./GettingStarted";
import { Journey } from "./Journey";
import { baselineOption, journeySteps, pickTwin, reviewTwin, twinFacts } from "./overview";
import { cardChips } from "./SpaceCard";

const html = (node: React.ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);

const scan = (over: Partial<Scan>): Scan => ({
  id: "s1", space_id: "sp", twin_id: null, kind: "photo_set", status: "queued", stage: null, progress: 0, quality: {}, error: null,
  level_id: "L0", scale_reference: null, created_at: "2026-10-07T01:00:00Z", completed_at: null, data_deleted_at: null, ...over,
});

const dim = (value: number) => ({ value, unit: "m", confidence: 1, verify: false, tolerance: 0.01 });
const twin = (over: Partial<Twin>): Twin => ({
  id: "t1", space_id: "sp", version: 1, status: "published", source: "manual", scale_factor: 1, created_at: "", updated_at: "",
  assets: {}, asset_urls: {}, dimension_report: {}, layout: { walls: [], rooms: [], objects: [] } as unknown as Twin["layout"], ...over,
});

const summary = (over: Partial<SpaceSummary>): SpaceSummary => ({
  space: {} as SpaceSummary["space"], latest_twin: null, twins: 0, scans: 0, scans_in_progress: 0, options: 0, scenarios: 0, cameras: 0, ...over,
});

describe("twin helpers", () => {
  it("shows the published twin, else the newest, and finds one waiting for review", () => {
    const a = twin({ id: "a", status: "review" });
    const b = twin({ id: "b", status: "published" });
    expect(pickTwin([a, b])?.id).toBe("b");
    expect(pickTwin([a])?.id).toBe("a");
    expect(pickTwin([])).toBeNull();
    expect(reviewTwin([a, b])?.id).toBe("a");
    expect(reviewTwin([b])).toBeNull();
  });

  it("sums room areas and reads the ceiling", () => {
    const t = twin({
      dimension_report: { ceiling_height: 2.8, rooms: [{ floor_area: dim(40) }, { floor_area: dim(12.5) }] as never },
      layout: { walls: [{}], rooms: [], objects: [{}, {}] } as unknown as Twin["layout"],
    });
    expect(twinFacts(t)).toEqual({ area: 52.5, ceiling: 2.8, rooms: 2, objects: 2, empty: false });
    expect(twinFacts(twin({})).empty).toBe(true);
    expect(twinFacts(twin({ dimension_report: { rooms: [{ floor_area: dim(10), height: dim(3) }] as never } })).ceiling).toBe(3);
  });

  it("opens the editor on the as-built option", () => {
    const o = (id: string, is_baseline: boolean) => ({ id, is_baseline }) as Option;
    expect(baselineOption([o("x", false), o("y", true)])?.id).toBe("y");
    expect(baselineOption([o("x", false)])?.id).toBe("x");
    expect(baselineOption([])).toBeNull();
  });
});

describe("space journey", () => {
  it("marks steps done from the summary counts", () => {
    const steps = journeySteps(summary({ latest_twin: { id: "t", version: 1, status: "published", source: "manual" }, options: 3, cameras: 2 }), true);
    expect(steps.map((s) => [s.id, s.done])).toEqual([["capture", true], ["plan", true], ["live", true], ["simulate", false]]);
    expect(steps[1].status).toBe("3 options to compare");
    expect(steps[2].status).toBe("2 cameras");
    const fresh = journeySteps(summary({ scans: 1 }), false);
    expect(fresh[0]).toMatchObject({ done: false, status: "1 capture so far", cta: "Start" });
    expect(fresh[1].status).toBe("After the twin is ready");
  });

  it("renders progress and the next step", () => {
    const out = html(<Journey spaceId="sp" hasTwin summary={summary({ latest_twin: { id: "t", version: 1, status: "published", source: "manual" }, options: 1 })} />);
    expect(out).toContain("1 of 4 done");
    expect(out).toContain("Next up");
    expect(out).toContain('href="/spaces/sp/cameras"');
    expect(out).toContain("Auto-generate proposes three layouts");
  });
});

describe("captures", () => {
  it("titles captures by what went in", () => {
    expect(captureTitle(scan({ quality: { photos: [{}, {}, {}] } }))).toBe("3 photos");
    expect(captureTitle(scan({ quality: { photos: [{}] } }))).toBe("1 photo");
    expect(captureTitle(scan({}))).toBe("Photo set");
    expect(captureTitle(scan({ kind: "video_upload", quality: { video: { duration_s: 48.6 } } }))).toBe("Walkthrough video · 0:48");
    expect(captureTitle(scan({ kind: "phone_capture", quality: { depth: { frames: 10 } } }))).toBe("AR capture · LiDAR");
    expect(captureTitle(scan({ kind: "phone_capture", quality: { video: { duration_s: 125 } } }))).toBe("AR capture · 2:05");
  });

  it("puts the Lab verdict first, then the scan status", () => {
    expect(captureState(scan({ status: "review", lab_verdict: { level: "works", headline: "It works", score: 86.4 } }))).toMatchObject({ label: "Works · 86", tone: "ok", detail: "It works" });
    expect(captureState(scan({ status: "review", lab_verdict: { level: "partial", headline: "Partly there", score: 61 } })).label).toBe("Partly works · 61");
    expect(captureState(scan({ status: "failed", error: "too few points", lab_verdict: { level: "failed", headline: "Too few points", score: 0 } }))).toMatchObject({ label: "Didn't work", tone: "err", detail: "Too few points" });
    // a retried scan that is processing again shows progress, not the old verdict
    expect(captureState(scan({ status: "processing", stage: "fusion", lab_verdict: { level: "failed", headline: "x", score: 0 } }))).toMatchObject({ label: "Processing", busy: true, detail: "Building the 3D point cloud" });
    expect(captureState(scan({ status: "failed", error: "boom" }))).toMatchObject({ label: "Didn't work", detail: "boom" });
    expect(captureState(scan({ status: "uploading" })).label).toBe("Upload unfinished");
    expect(captureState(scan({ status: "cancelled", data_deleted_at: "x" })).detail).toBe("Raw data deleted");
    expect(isActiveScan(scan({ status: "processing" }))).toBe(true);
    expect(isActiveScan(scan({ status: "uploading" }))).toBe(false);
  });

  it("lists captures with Lab links, live progress and a review shortcut", () => {
    useAuth.setState({ user: { id: "u", org_id: "o", email: "a@b.c", name: "A", role: "admin", is_active: true, created_at: "" }, token: "t" });
    const out = html(<CaptureList onChanged={() => undefined} limit={2} scans={[
      scan({ id: "p1", status: "processing", stage: "masking", progress: 0.2, quality: { photos: [{}, {}] } }),
      scan({ id: "r1", status: "review", twin_id: "tw", lab_verdict: { level: "works", headline: "It works", score: 90 } }),
      scan({ id: "f1", status: "failed" }),
    ]} />);
    expect(out).toContain('href="/scans/p1"');
    expect(out).toContain("Hiding people &amp; faces");
    expect(out).toContain('role="progressbar"');
    expect(out).toContain('href="/twins/tw/review"');
    expect(out).toContain("Works · 90");
    expect(out).not.toContain('href="/scans/f1"');
    expect(out).toContain("Show all 3 captures");
    useAuth.setState({ user: null, token: null });
  });
});

describe("space cards", () => {
  it("summarises twin, cameras and captures", () => {
    const s = summary({ latest_twin: { id: "t", version: 1, status: "published", source: "scan" }, cameras: 2, scans: 3, options: 2 });
    expect(cardChips({ summary: s, live: 1 }).map((c) => [c.tone, c.label])).toEqual([
      ["ok", "Twin ready"], ["live", "1 camera live"], ["default", "3 captures"], ["default", "2 options"],
    ]);
    expect(cardChips({ summary: summary({ scans: 2, scans_in_progress: 1 }), live: 0 }).map((c) => c.label)).toEqual(["No twin yet", "1 capture processing"]);
    expect(cardChips({ summary: summary({ latest_twin: { id: "t", version: 2, status: "review", source: "scan" } }), live: 0 })[0].label).toBe("Twin needs review");
  });

  it("renders the getting-started steps", () => {
    const out = html(<GettingStarted onDismiss={() => undefined} />);
    expect(out).toContain("Getting started");
    expect(out).toContain('href="/samples"');
    expect(out.match(/class="gs-step"/g)).toHaveLength(3);
    expect(out).toContain('aria-label="Hide getting started"');
  });
});

describe("capture form helpers", () => {
  it("builds capture hints and flags out-of-range values", () => {
    expect(parseHints({ height: "1,45", fov: "" }, "upload")).toEqual({ hints: { source: "upload", camera_height_m: 1.45 }, errors: {} });
    expect(parseHints({ height: "", fov: "66.66" }, "browser").hints).toEqual({ source: "browser", hfov_deg: 66.7 });
    expect(Object.keys(parseHints({ height: "5", fov: "10" }, "upload").errors)).toEqual(["height", "fov"]);
    expect(parseHints({ height: "abc", fov: "" }, "upload").errors.height).toMatch(/between 0.3 and 3 m/);
  });

  it("refuses videos the API would refuse", () => {
    expect(videoProblem({ duration: 3.2, width: 1280, height: 720 }, 1000)).toMatch(/only 3.2 s/);
    expect(videoProblem({ duration: 25 * 60, width: 1280, height: 720 }, 1000)).toMatch(/20 minutes/);
    expect(videoProblem({ duration: 30, width: 320, height: 240 }, 1000)).toMatch(/too low/);
    expect(videoProblem({ duration: null, width: 1920, height: 1080 }, 1000)).toBeNull();
    expect(videoProblem({ duration: 40, width: 1920, height: 1080 }, 5 * 1024 ** 3)).toMatch(/4 GB/);
    expect(videoProblem(null, 1000)).toBeNull();
  });

  it("points phones at a LAN address instead of localhost", () => {
    const loc = (host: string, port = "5173", protocol = "http:") => ({ protocol, hostname: host, port, origin: `${protocol}//${host}${port ? `:${port}` : ""}` });
    expect(phoneApiBase(loc("localhost"), "192.168.1.20")).toBe("http://192.168.1.20:5173/api/v1");
    expect(phoneApiBase(loc("localhost"), null)).toBe("http://localhost:5173/api/v1");
    expect(phoneApiBase(loc("twin.example.com", "", "https:"), "10.0.0.2")).toBe("https://twin.example.com/api/v1");
    expect(phoneApiBase(loc("127.0.0.1", "8000"), "10.0.0.5")).toBe("http://10.0.0.5:8000/api/v1");
  });
});
