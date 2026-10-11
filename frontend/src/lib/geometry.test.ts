import { describe, expect, it } from "vitest";

import type { Layout, LayoutObject } from "../api/types";
import { offsetPolygon } from "../plan/planMath";
import { alignmentSnap, footprint, liveCollisions, normAngle, overlapDepth, pointInPolygon, polygonArea, polygonDistance } from "./geometry";

const obj = (id: string, x: number, y: number, w = 1, d = 1, extra: Partial<LayoutObject> = {}): LayoutObject => ({
  id, level: "L0", library_id: null, category: "table", position: [x, y], elevation: 0, rotation: 0, size: [w, d, 0.75], shape: "box", seats: 0, ...extra,
});

const layout = (objects: LayoutObject[]): Layout => ({
  schema_version: 1, units: "m", space_type: "cafe", levels: [{ id: "L0", name: "G", elevation: 0, height: 3 }], rooms: [], walls: [
    { id: "w", level: "L0", a: [0, 0], b: [10, 0], thickness: 0.2, height: 3, kind: "wall" },
  ], openings: [{ id: "d", wall_id: "w", kind: "door", offset: 5, width: 1, height: 2.1, sill: 0, is_exit: true, is_entrance: true, swing: "in" }],
  columns: [], stairs: [], zones: [], key_points: [], objects, routes: [], constraints: {} as any, materials: { floor: "#fff", walls: "#eee", ceiling: "#fff" }, metadata: {},
});

describe("plan geometry", () => {
  it("builds rotated footprints", () => {
    const fp = footprint(obj("a", 0, 0, 2, 1, { rotation: Math.PI / 2 }));
    const xs = fp.map((p) => p[0]), ys = fp.map((p) => p[1]);
    expect(Math.max(...xs) - Math.min(...xs)).toBeCloseTo(1);
    expect(Math.max(...ys) - Math.min(...ys)).toBeCloseTo(2);
    expect(polygonArea(fp)).toBeCloseTo(2);
  });
  it("detects overlap and measures clear gaps", () => {
    expect(overlapDepth(footprint(obj("a", 0, 0)), footprint(obj("b", 0.5, 0)))).toBeCloseTo(0.5);
    expect(overlapDepth(footprint(obj("a", 0, 0)), footprint(obj("b", 2, 0)))).toBe(0);
    expect(polygonDistance(footprint(obj("a", 0, 0)), footprint(obj("b", 2.2, 0)))).toBeCloseTo(1.2);
  });
  it("tests points in polygons", () => {
    expect(pointInPolygon([0.2, 0.2], footprint(obj("a", 0, 0)))).toBe(true);
    expect(pointInPolygon([2, 2], footprint(obj("a", 0, 0)))).toBe(false);
  });
  it("flags collisions but lets chairs tuck under tables and objects stand in door gaps", () => {
    const l = layout([obj("t1", 2, 2), obj("t2", 2.5, 2), obj("c", 2, 2.6, 0.45, 0.5, { category: "chair" }), obj("inDoor", 5, 0, 0.5, 0.5)]);
    const hits = liveCollisions(l);
    expect(hits.has("t1") && hits.has("t2")).toBe(true);
    expect(hits.has("c")).toBe(false);
    expect(hits.has("inDoor")).toBe(false);
    const intoWall = layout([obj("x", 2, 0.1)]);
    expect(liveCollisions(intoWall).has("x")).toBe(true);
  });
  it("snaps to alignment guides", () => {
    const r = alignmentSnap(obj("m", 3.03, 5), [obj("o", 3, 1)], 0.1);
    expect(r.pos[0]).toBeCloseTo(3);
    expect(r.guides.length).toBeGreaterThan(0);
  });
  it("offsets closed wall loops inwards to the room outline", () => {
    const inner = offsetPolygon([[0, 0], [4, 0], [4, 3], [0, 3]], 0.1);
    expect(polygonArea(inner)).toBeCloseTo(3.8 * 2.8);
    const cw = offsetPolygon([[0, 3], [4, 3], [4, 0], [0, 0]], 0.1); // clockwise input
    expect(polygonArea(cw)).toBeCloseTo(3.8 * 2.8);
  });
  it("normalises angles", () => {
    expect(normAngle(3 * Math.PI)).toBeCloseTo(-Math.PI);
    expect(normAngle(-Math.PI / 2)).toBeCloseTo(-Math.PI / 2);
  });
});
