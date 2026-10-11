import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { HistogramChartData, PlanData, TrajectoryData } from "../api/lab";
import { LabContext } from "./context";
import { labFixture, type LabMockState } from "./fixtures";
import { HistogramChart } from "./HistogramChart";
import { JsonView } from "./JsonView";
import { labRevision } from "./model";
import { PlanPreview } from "./PlanPreview";
import { StageTimeline } from "./StageTimeline";
import { TrajectoryPlot } from "./TrajectoryPlot";
import { VerdictHero, type HeroActions } from "./VerdictHero";

const NOW = Date.parse("2026-10-07T10:00:00Z");
const html = (node: ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
const noop = async () => {};
const actions: HeroActions = { canUpload: true, captureHref: "/spaces/s/capture", onCancel: noop, onRetry: noop, onDownload: () => {} };

function withLab(state: LabMockState, node: (lab: ReturnType<typeof labFixture>) => ReactNode, step?: number) {
  const lab = labFixture(state, { now: NOW, step });
  return html(
    <LabContext.Provider value={{ lab, rev: labRevision(lab), run: lab.run_id ?? "", openImage: () => {}, engineLink: "/admin" }}>
      {node(lab)}
    </LabContext.Provider>,
  );
}

describe("VerdictHero", () => {
  it("celebrates a working twin with its score, ground truth and the review action", () => {
    const out = withLab("works", (lab) => <VerdictHero lab={lab} now={NOW} stale={false} fallback={false} actions={actions} />);
    expect(out).toContain("It works: your room is now a 3D twin");
    expect(out).toContain("Twin ready");
    expect(out).toContain("orbi-happy");
    expect(out).toContain('aria-valuenow="77"');
    expect(out).toContain("Camera path within 6.8 cm of motion-capture ground truth");
    expect(out).toContain('href="/twins/mock-twin/review"');
    expect(out).toContain("Download report (JSON)");
    expect(out).not.toContain("Try again with tips");
  });

  it("shows a partial result with a curious Orbi", () => {
    const out = withLab("partial", (lab) => <VerdictHero lab={lab} now={NOW} stale={false} fallback={false} actions={actions} />);
    expect(out).toContain("orbi-curious");
    expect(out).toContain("Twin ready · needs a check");
    expect(out).toContain("Next steps");
  });

  it("explains a failure in the Lab's voice with tips and a retry", () => {
    const out = withLab("failed", (lab) => <VerdictHero lab={lab} now={NOW} stale={true} fallback={false} actions={actions} />);
    expect(out).toContain("Hmm — not enough overlap between photos");
    expect(out).toContain("orbi-sad");
    expect(out).toContain("How to make it work");
    expect(out).toContain('href="/spaces/s/capture"');
    expect(out).toContain("Try again with tips");
    expect(out).toContain("Process again");
    expect(out).toContain("Reconnecting");
    expect(out).not.toContain("quality<br/>score");
  });

  it("hides actions the user may not take", () => {
    const out = withLab("failed", (lab) => <VerdictHero lab={lab} now={NOW} stale={false} fallback={false} actions={{ ...actions, canUpload: false }} />);
    expect(out).not.toContain("Try again with tips");
    expect(out).not.toContain("Process again");
  });

  it("shows live progress while processing", () => {
    const out = withLab("processing", (lab) => <VerdictHero lab={lab} now={NOW} stale={false} fallback={false} actions={actions} />);
    expect(out).toContain("Building the 3D point cloud…");
    expect(out).toContain("Step 5 of 10");
    expect(out).toContain("fusing depth maps 47/84");
    expect(out).toContain("orbi-thinking");
    expect(out).toContain('aria-valuenow="60"');
    expect(out).toContain("Cancel processing");
  });
});

describe("StageTimeline", () => {
  it("renders ten stages with their status, numbers and pictures", () => {
    const out = withLab("works", (lab) => <StageTimeline lab={lab} now={NOW} isExpanded={() => true} onToggle={() => {}} />);
    expect(out.match(/class="lab-step /g)).toHaveLength(10);
    expect(out.match(/lab-step done/g)).toHaveLength(10);
    expect(out).toContain("Picking the sharpest frames");
    expect(out).toContain("36 of 38 photos usable");
    expect(out).toContain("Cameras placed");
    expect(out).toContain("lab-thumb");
    expect(out).toContain('aria-expanded="true"');
  });

  it("marks the running stage, explains the next ones and keeps pending cards closed", () => {
    const out = withLab("processing", (lab) => <StageTimeline lab={lab} now={NOW} isExpanded={() => true} onToggle={() => {}} />, 4);
    expect(out).toContain("lab-step running");
    expect(out.match(/lab-step pending/g)).toHaveLength(5);
    expect(out).toContain("Up next");
    expect(out).toContain("Furniture-shaped clusters of points");
    expect(out).toContain("Previews appear when this step finishes.");
    expect(out.match(/aria-expanded=/g)).toHaveLength(5); // only started stages can be opened
  });

  it("says why skipped stages did not run", () => {
    const out = withLab("failed", (lab) => <StageTimeline lab={lab} now={NOW} isExpanded={() => false} onToggle={() => {}} />);
    expect(out).toContain("Stopped here");
    expect(out.match(/Not reached: the run stopped at an earlier step\./g)).toHaveLength(6);
  });
});

describe("SVG views", () => {
  it("draws the camera path with start and end markers", () => {
    const traj: TrajectoryData = { cameras: [{ i: 0, p: [0, 0, 1.4], d: [1, 0, 0] }, { i: 1, p: [1, 0.5, 1.4], d: [1, 0, 0] }, { i: 2, p: [2, 0, 1.4], d: [0, 1, 0] }], units: "m", frame: "plan" };
    const out = renderToStaticMarkup(<TrajectoryPlot data={traj} width={360} height={240} />);
    expect(out).toContain('aria-label="Top view of the camera path: 3 camera positions, 2.2 m walked"');
    expect(out.match(/<line [^>]*stroke-width="2.6"/g)).toHaveLength(2);
    expect(out).toContain(">Start<");
    expect(out).toContain(">End<");
    expect(out).toContain("color-mix(in oklab, var(--accent)");
  });

  it("marks floor, camera and ceiling on the height histogram", () => {
    const chart: HistogramChartData = { type: "histogram", bin_m: 0.02, origin_m: -0.1, values: Array.from({ length: 150 }, (_, i) => (i === 5 ? 20000 : i === 140 ? 9000 : 0)), marks: { floor: 0, ceiling: 2.7 } };
    const out = renderToStaticMarkup(<HistogramChart chart={chart} width={360} height={260} cameraHeight={1.4} />);
    expect(out).toContain(">Floor<");
    expect(out).toContain(">Ceiling<");
    expect(out).toContain(">Camera<");
    expect(out).toContain(">2.70 m<");
    expect(out).toContain("points (√ scale)"); // narrow: the short caption
    expect(renderToStaticMarkup(<HistogramChart chart={chart} width={520} height={260} />)).toContain("square-root scale");
  });

  it("draws the plan with walls, a door, a window and its size", () => {
    const plan: PlanData = {
      outline: [[0, 0], [5, 0], [5, 4], [0, 4]],
      walls: [{ id: "w1", a: [0, -0.07], b: [5, -0.07], thickness: 0.14 }, { id: "w2", a: [5.07, 0], b: [5.07, 4], thickness: 0.14 }],
      openings: [{ kind: "door", wall_id: "w1", offset: 1, width: 0.9 }, { kind: "window", wall_id: "w2", offset: 2, width: 1.2 }],
    };
    const out = renderToStaticMarkup(<PlanPreview plan={plan} width={400} height={300} />);
    expect(out).toContain('aria-label="Floor plan: 2 walls, 1 door, 1 window"');
    expect(out).toContain("lab-plan-open door");
    expect(out).toContain("lab-plan-open window");
    expect(out).toContain(">5.00 m<");
    expect(out).toContain(">4.00 m<");
  });
});

describe("JsonView", () => {
  it("renders nested data as collapsible, typed values", () => {
    const out = renderToStaticMarkup(<JsonView data={{ score: 77, ok: true, name: "x", missing: null, p: [1, 2, 3], list: [{ a: 1 }] }} />);
    expect(out).toContain('<span class="j-num">77</span>');
    expect(out).toContain('<span class="j-bool">true</span>');
    expect(out).toContain('<span class="j-str">&quot;x&quot;</span>');
    expect(out).toContain('<span class="j-null">null</span>');
    expect(out).toContain("[ 1 item ]");
    expect(out).toContain("<details");
  });
});
