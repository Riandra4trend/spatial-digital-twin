import { describe, expect, it } from "vitest";

import { labelBox, placeLabels, type PlanLabel } from "./planMath";

const L = (key: string, text: string, x: number, y: number, anchor: PlanLabel["anchor"] = "middle"): PlanLabel =>
  ({ key, text, x, y, fontSize: 10, anchor });

describe("placeLabels", () => {
  it("keeps labels in priority order and drops the ones that would overlap", () => {
    const out = placeLabels([L("zone", "Kitchen", 100, 100), L("obj", "Kitchen island", 102, 103), L("far", "Seating", 300, 100)]);
    expect(out.map((l) => l.key)).toEqual(["zone", "far"]);
  });

  it("keeps labels that sit side by side or stacked without touching", () => {
    const out = placeLabels([L("a", "Bar", 100, 100), L("b", "Bar", 100, 120), L("c", "Bar", 140, 100, "start")]);
    expect(out).toHaveLength(3);
  });

  it("ignores empty labels", () => {
    expect(placeLabels([L("a", "", 0, 0), L("b", "Door", 0, 0)]).map((l) => l.key)).toEqual(["b"]);
  });

  it("measures start- and middle-anchored labels around their anchor", () => {
    const [x0, , x1] = labelBox(L("m", "abcd", 100, 50), 0);
    expect((x0 + x1) / 2).toBeCloseTo(100);
    const [s0] = labelBox(L("s", "abcd", 100, 50, "start"), 0);
    expect(s0).toBe(100);
  });
});
