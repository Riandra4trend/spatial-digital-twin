// Binary little-endian PLY (x y z float32 + red green blue uchar), the same layout as backend lab.ply_bytes.
// Used by the DEV fixture's point cloud; the browser reads PLY with three's PLYLoader.

export interface ColoredPoints {
  /** x, y, z per point (metres, z up). */
  positions: ArrayLike<number>;
  /** r, g, b per point, 0-255. */
  colors: ArrayLike<number>;
}

export function plyBytes({ positions, colors }: ColoredPoints): Uint8Array {
  const n = Math.floor(positions.length / 3);
  const header = [
    "ply", "format binary_little_endian 1.0", `element vertex ${n}`,
    "property float x", "property float y", "property float z",
    "property uchar red", "property uchar green", "property uchar blue", "end_header",
  ].join("\n") + "\n";
  const head = new TextEncoder().encode(header);
  const out = new Uint8Array(head.length + n * 15);
  out.set(head, 0);
  const view = new DataView(out.buffer, head.length);
  for (let i = 0; i < n; i++) {
    const o = i * 15;
    view.setFloat32(o, positions[i * 3], true);
    view.setFloat32(o + 4, positions[i * 3 + 1], true);
    view.setFloat32(o + 8, positions[i * 3 + 2], true);
    view.setUint8(o + 12, Math.max(0, Math.min(255, Math.round(colors[i * 3]))));
    view.setUint8(o + 13, Math.max(0, Math.min(255, Math.round(colors[i * 3 + 1]))));
    view.setUint8(o + 14, Math.max(0, Math.min(255, Math.round(colors[i * 3 + 2]))));
  }
  return out;
}

/** Bytes → base64 (chunked, so large buffers do not overflow the argument list). */
export function toBase64(bytes: Uint8Array): string {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
