import { describe, expect, it } from "vitest";

import { ART_PAIRS, hashString, seedArt, seedGradient } from "./art";

describe("seeded art", () => {
  it("hashes deterministically (FNV-1a)", () => {
    expect(hashString("")).toBe(0x811c9dc5);
    expect(hashString("a")).toBe(0xe40c292c);
    expect(hashString("space-1")).toBe(hashString("space-1"));
  });

  it("gives the same art for the same id and varied art across ids", () => {
    expect(seedArt("e6e9669bc1ef47f8bbe2f26e2c95faca")).toEqual(seedArt("e6e9669bc1ef47f8bbe2f26e2c95faca"));
    const pairs = new Set(Array.from({ length: 40 }, (_, i) => seedArt(`space-${i}`).from));
    expect(pairs.size).toBeGreaterThan(4);
  });

  it("builds a CSS gradient from a known pair", () => {
    const art = seedArt("x");
    expect(ART_PAIRS.some(([a, b]) => a === art.from && b === art.to)).toBe(true);
    expect(seedGradient("x")).toBe(`linear-gradient(${art.angle}deg, ${art.from} 0%, ${art.to} 100%)`);
    expect(art.spot[0]).toBeGreaterThanOrEqual(15);
    expect(art.spot[0]).toBeLessThan(85);
  });
});
