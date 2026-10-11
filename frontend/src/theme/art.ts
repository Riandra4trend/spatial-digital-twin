/** Deterministic, seeded decorative art (space avatars and card headers). */

/** 32-bit FNV-1a hash of a string. */
export function hashString(s: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/** Warm and holo colour pairs; every pair keeps a white icon readable as decoration. */
export const ART_PAIRS: readonly (readonly [string, string])[] = [
  ["#FF9A4D", "#FF5E8A"],
  ["#FFA45C", "#F2602F"],
  ["#FF7A9A", "#9C7BFF"],
  ["#6E54F5", "#3BA7F5"],
  ["#22B796", "#3B8FE8"],
  ["#F5A524", "#FF6A4A"],
  ["#9C7BFF", "#FF8A5C"],
  ["#14A08F", "#6E54F5"],
];

export interface SeedArt {
  from: string;
  to: string;
  angle: number;
  /** Position (percent) of a soft highlight, for layered radial art. */
  spot: [number, number];
  /** `linear-gradient(...)` ready for a CSS background. */
  gradient: string;
}

/** Stable art for an id: the same seed always gives the same colours. */
export function seedArt(seed: string): SeedArt {
  const h = hashString(seed || "spatial-twin");
  const [from, to] = ART_PAIRS[h % ART_PAIRS.length];
  const angle = 110 + ((h >>> 5) % 7) * 15;
  const spot: [number, number] = [15 + ((h >>> 11) % 70), 10 + ((h >>> 17) % 50)];
  return { from, to, angle, spot, gradient: `linear-gradient(${angle}deg, ${from} 0%, ${to} 100%)` };
}

/** Shorthand for `seedArt(seed).gradient`. */
export function seedGradient(seed: string): string {
  return seedArt(seed).gradient;
}
