// Pure helpers for the point-cloud preview (covered by cloudMath.test.ts).

export interface Box3Like { min: [number, number, number]; max: [number, number, number] }

/**
 * Bounds that ignore stray points: the `lo`-`hi` quantiles per axis (on an even sample of at most `maxSamples`
 * points). Sparse structure-from-motion clouds often have a few points metres away from the room, which would
 * otherwise shrink the room to a speck when the camera frames the whole box.
 */
export function robustBounds(positions: ArrayLike<number>, lo = 0.02, hi = 0.98, maxSamples = 20_000): Box3Like | null {
  const n = Math.floor(positions.length / 3);
  if (n === 0) return null;
  const step = Math.max(1, Math.floor(n / maxSamples));
  const axes: number[][] = [[], [], []];
  for (let i = 0; i < n; i += step) {
    const x = positions[i * 3];
    const y = positions[i * 3 + 1];
    const z = positions[i * 3 + 2];
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue;
    axes[0].push(x);
    axes[1].push(y);
    axes[2].push(z);
  }
  if (!axes[0].length) return null;
  const q = (arr: number[], f: number) => arr[Math.min(arr.length - 1, Math.max(0, Math.round(f * (arr.length - 1))))];
  const min = [0, 0, 0] as [number, number, number];
  const max = [0, 0, 0] as [number, number, number];
  axes.forEach((a, k) => {
    a.sort((u, v) => u - v);
    // with few points every point counts
    const [l, h] = a.length < 50 ? [0, 1] : [lo, hi];
    min[k] = q(a, l);
    max[k] = q(a, h);
  });
  return { min, max };
}

/**
 * How to draw the points: dense clouds use world-sized points (about the spacing between neighbours, so surfaces
 * look closed); sparse ones use a fixed screen size so a few thousand points stay visible from any distance.
 */
export function pointStyle(count: number, box: Box3Like | null): { attenuate: boolean; size: number } {
  if (count < 30_000 || !box) return { attenuate: false, size: count < 5_000 ? 4.5 : 3 };
  const sx = box.max[0] - box.min[0];
  const sy = box.max[1] - box.min[1];
  const sz = box.max[2] - box.min[2];
  const area = 2 * (sx * sy + sy * sz + sx * sz) || 1;
  const spacing = Math.sqrt(area / count);
  return { attenuate: true, size: Math.min(0.075, Math.max(0.004, spacing * 1.6)) };
}
