import { describe, expect, it } from "vitest";

import type { Layout } from "../api/types";
import {
  availableLayers,
  compareRow,
  fmtDelta,
  groupViolations,
  issueSummary,
  LAYER_DEFS,
  sentence,
  TOOLS,
  toolForKey,
  twinLayerAvailability,
  underlayImageUrl,
} from "./editorModel";

describe("sentence", () => {
  it("turns ids into sentence case", () => {
    expect(sentence("dance_floor")).toBe("Dance floor");
    expect(sentence("table")).toBe("Table");
    expect(sentence("Booth for 4")).toBe("Booth for 4");
    expect(sentence("")).toBe("");
    expect(sentence(null)).toBe("");
  });
});

describe("tools", () => {
  it("has unique ids and shortcut keys", () => {
    expect(new Set(TOOLS.map((t) => t.id)).size).toBe(TOOLS.length);
    const keys = TOOLS.map((t) => t.key).filter(Boolean);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("maps plain keys to tools, case-insensitively", () => {
    expect(toolForKey("w")).toBe("wall");
    expect(toolForKey("W")).toBe("wall");
    expect(toolForKey("v")).toBe("select");
    expect(toolForKey("q")).toBeNull();
    expect(toolForKey("")).toBeNull();
  });
});

describe("issueSummary", () => {
  it("splits errors and warnings with correct plurals", () => {
    expect(issueSummary({ errors: 1, warnings: 2 })).toMatchObject({
      tone: "err", label: "1 error · 2 warnings",
      parts: [{ tone: "err", text: "1 error", count: 1, word: "error" }, { tone: "warn", text: "2 warnings", count: 2, word: "warnings" }],
    });
    expect(issueSummary({ errors: 3, warnings: 0 })?.label).toBe("3 errors");
    expect(issueSummary({ errors: 0, warnings: 1 })).toMatchObject({ tone: "warn", label: "1 warning" });
  });

  it("reports a clean layout and no evaluation", () => {
    expect(issueSummary({ errors: 0, warnings: 0 })).toEqual({ tone: "ok", errors: 0, warnings: 0, label: "No issues", parts: [] });
    expect(issueSummary(null)).toBeNull();
  });
});

describe("groupViolations", () => {
  it("puts error groups first, then bigger groups", () => {
    const groups = groupViolations([
      { rule: "aisle", severity: "warning" },
      { rule: "collision", severity: "error" },
      { rule: "aisle", severity: "warning" },
      { rule: "door_clearance", severity: "warning" },
      { rule: "exit_distance", severity: "info" },
    ]);
    expect(groups.map(([rule, items]) => `${rule}:${items.length}`)).toEqual(["collision:1", "aisle:2", "door_clearance:1", "exit_distance:1"]);
  });
});

describe("layers", () => {
  it("hides scan-only layers for drawn twins", () => {
    const keys = availableLayers({ splat: false, points: false, underlay: false }).map((l) => l.key);
    expect(keys).not.toContain("photoreal");
    expect(keys).not.toContain("points");
    expect(keys).not.toContain("underlay");
    expect(keys).toContain("zones");
    expect(availableLayers({ splat: true, points: true, underlay: true })).toHaveLength(LAYER_DEFS.length);
  });

  it("reads availability from asset urls and the layout", () => {
    expect(twinLayerAvailability({ splat_web: "u", points: "p" }, null)).toEqual({ splat: true, points: true, underlay: false });
    expect(twinLayerAvailability(undefined, { underlay: { uri: "k" } } as unknown as Layout)).toEqual({ splat: false, points: false, underlay: true });
  });

  it("finds the signed image of the imported plan used as underlay", () => {
    const layout = { underlay: { uri: "floorplans/a/plan.png", width_px: 10, height_px: 10, transform: [1, 0, 0, 1, 0, 0], opacity: 0.5, visible: true } } as Pick<Layout, "underlay">;
    const plans = [
      { image_url: "http://x/other", result: { image: { key: "floorplans/b/plan.png" } } },
      { image_url: "http://x/signed", result: { image: { key: "floorplans/a/plan.png" } } },
    ];
    expect(underlayImageUrl(layout, plans)).toBe("http://x/signed");
    expect(underlayImageUrl(layout, [plans[0]])).toBeNull();
    expect(underlayImageUrl({ underlay: null }, plans)).toBeNull();
    expect(underlayImageUrl(layout, null)).toBeNull();
  });
});

describe("compareRow", () => {
  it("highlights the best value and computes deltas against the first column", () => {
    const r = compareRow([32, 36, 30], "high");
    expect([...r.best]).toEqual([1]);
    expect(r.deltas).toEqual([null, 4, -2]);
    expect(r.verdicts).toEqual([null, "better", "worse"]);
  });

  it("treats lower-is-better metrics and ties", () => {
    const r = compareRow([2, 0, 0], "low");
    expect([...r.best]).toEqual([1, 2]);
    expect(r.verdicts).toEqual([null, "better", "better"]);
  });

  it("does not highlight when every value is the same or only one exists", () => {
    expect(compareRow([0, 0], "low").best.size).toBe(0);
    expect(compareRow([0, 0], "low").verdicts).toEqual([null, "same"]);
    expect(compareRow([5, null], "high").best.size).toBe(0);
    expect(compareRow([null, 4], "high").deltas).toEqual([null, null]);
  });

  it("has no verdicts for neutral metrics", () => {
    expect(compareRow([1, 2], null)).toEqual({ best: new Set(), deltas: [null, 1], verdicts: [null, null] });
  });
});

describe("fmtDelta", () => {
  it("formats signed differences with a real minus sign", () => {
    expect(fmtDelta(3)).toBe("+3");
    expect(fmtDelta(-0.44, 1, " m")).toBe("−0.4 m");
    expect(fmtDelta(0.04, 1, " m²")).toBe("±0 m²");
    expect(fmtDelta(-0.0001)).toBe("±0");
    expect(fmtDelta(null)).toBe("");
  });
});
