// Realistic GET /scans/{id}/lab responses for the Pipeline Lab in four states (works, partial, failed, processing),
// mirroring what backend/app/pipeline/lab.py records. Used by the vitest tests and, in development builds only, by
// the page's `?mock=works|partial|failed|processing` switch (`&play=1` animates a run from the first stage to the
// verdict). Every artifact is a data: URL: pictures are drawn procedurally as SVG (stand-ins for the real JPEG
// previews), JSON artifacts are inlined and the point cloud is a generated binary PLY.
import type {
  HistogramChartData, LabArtifact, LabCapabilities, LabInput, LabObject, LabResponse, LabStage, LabStageName,
  LabStageVerdict, LabVerdict, PlanData, ScaleFacts, TrajectoryCamera, TrajectoryData,
} from "../api/lab";
import { LAB_STAGE_NAMES } from "../api/lab";
import type { Vec2, Vec3 } from "../api/types";
import { plyBytes, toBase64 } from "./ply";

export type LabMockState = "works" | "partial" | "failed" | "processing";
export const LAB_MOCK_STATES: LabMockState[] = ["works", "partial", "failed", "processing"];

export function isLabMockState(v: unknown): v is LabMockState {
  return typeof v === "string" && (LAB_MOCK_STATES as string[]).includes(v);
}

/** The space the mock scans belong to (the page shows its name in the breadcrumbs). */
export const MOCK_SPACE = { id: "mock-space", name: "TUM office · real sample data", type: "office" } as const;

const TITLES: Record<LabStageName, string> = {
  ingest: "Reading your capture", keyframes: "Picking the sharpest frames", masking: "Hiding people & faces",
  reconstruction: "Finding camera positions & depth", fusion: "Building the 3D point cloud",
  scale: "Finding the floor & real-world scale", structure: "Tracing walls, doors & windows", objects: "Spotting furniture",
  assets: "Packaging the 3D twin", review: "Quality check",
};

// ------------------------------------------------------------------------------------------- helpers
function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const f1 = (v: number) => Math.round(v * 10) / 10;
const f3 = (v: number) => Math.round(v * 1000) / 1000;
const jsonUrl = (data: unknown) => `data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(data))}`;
const BG = "#181B22";
const PANEL = "#282C34";
const TEXT = "#F0EEEA";

function svgUrl(w: number, h: number, body: string, defs = ""): string {
  const doc = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">`
    + `<defs>${defs}</defs><rect width="${w}" height="${h}" fill="${BG}"/>${body}</svg>`;
  return `data:image/svg+xml,${encodeURIComponent(doc)}`;
}

const caption = (x: number, y: number, s: string, size = 11) =>
  `<text x="${x}" y="${y}" font-family="ui-monospace,Consolas,monospace" font-size="${size}" fill="${TEXT}" stroke="#000" stroke-width="2.6" paint-order="stroke" stroke-linejoin="round">${s}</text>`;

const SCENE_DEFS = `<filter id="fb" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="2.6"/></filter>`
  + `<linearGradient id="fl" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8C6B52"/><stop offset="1" stop-color="#5E4433"/></linearGradient>`;

/** A seeded, stylised photo of an office corner in a 160 × 120 box (walls, window, desk, chair, people). */
function roomScene(seed: number, opts: { people?: number; tint?: boolean } = {}): string {
  const r = rng(seed * 7919 + 17);
  const cx = 44 + r() * 72;
  const top = 16 + r() * 12;
  const bot = 62 + r() * 12;
  const L = (u: number, v: number): Vec2 => {
    const yt = 4 + u * (top - 4);
    const yb = bot + 34 - 34 * u;
    return [u * cx, yt + v * (yb - yt)];
  };
  const R = (u: number, v: number): Vec2 => {
    const yt = top + u * (6 - top);
    const yb = bot + 30 * u;
    return [cx + u * (160 - cx), yt + v * (yb - yt)];
  };
  const quad = (pts: Vec2[], fill: string, extra = "") => `<polygon points="${pts.map(([x, y]) => `${f1(x)},${f1(y)}`).join(" ")}" fill="${fill}" ${extra}/>`;
  const hue = 26 + r() * 10;
  let s = "";
  s += quad([[0, 0], [160, 0], [160, 6], [cx, top], [0, 4]], `hsl(${hue} 30% 92%)`);
  s += quad([[0, 4], [cx, top], [cx, bot], [0, bot + 34]], `hsl(${hue} 30% ${80 + r() * 5}%)`);
  s += quad([[cx, top], [160, 6], [160, bot + 30], [cx, bot]], `hsl(${hue + 4} 24% ${70 + r() * 5}%)`);
  s += quad([[0, bot + 34], [cx, bot], [160, bot + 30], [160, 120], [0, 120]], "url(#fl)");
  for (let k = 1; k < 6; k++) s += `<line x1="${f1(cx)}" y1="${f1(bot)}" x2="${f1(-60 + k * 56)}" y2="120" stroke="#4B3628" stroke-opacity="0.35" stroke-width="0.8"/>`;
  if (r() > 0.25) {
    const a = 0.12 + r() * 0.35;
    s += quad([L(a, 0.2), L(a + 0.3, 0.2), L(a + 0.3, 0.62), L(a, 0.62)], "#CFE8F5", `stroke="#FBF8F3" stroke-width="2"`);
    s += quad([L(a + 0.15, 0.2), L(a + 0.15, 0.62)], "none", `stroke="#FBF8F3" stroke-width="1.4"`);
  }
  if (r() > 0.4) s += quad([R(0.12, 0.18), R(0.36, 0.2), R(0.36, 0.5), R(0.12, 0.48)], "#E9DCCB", `stroke="#B49A7C" stroke-width="1"`);
  const dx = cx + 8 + r() * 26;
  const dy = bot + 10 + r() * 10;
  s += `<rect x="${f1(dx)}" y="${f1(dy)}" width="58" height="6" rx="1.5" fill="#7A5842"/>`;
  s += `<rect x="${f1(dx + 3)}" y="${f1(dy + 6)}" width="3" height="20" fill="#5A4031"/><rect x="${f1(dx + 52)}" y="${f1(dy + 6)}" width="3" height="20" fill="#5A4031"/>`;
  s += `<rect x="${f1(dx + 18)}" y="${f1(dy - 17)}" width="24" height="15" rx="1.5" fill="#2B2F3A"/><rect x="${f1(dx + 28)}" y="${f1(dy - 2)}" width="4" height="2" fill="#2B2F3A"/>`;
  if (r() > 0.3) {
    const chx = dx + 6 + r() * 30;
    s += `<rect x="${f1(chx)}" y="${f1(dy + 6)}" width="16" height="13" rx="4" fill="#3D4757"/><rect x="${f1(chx + 2)}" y="${f1(dy + 19)}" width="12" height="4" rx="2" fill="#2E3644"/>`;
  }
  if (r() > 0.5) s += `<circle cx="${f1(cx - 14)}" cy="${f1(bot + 4)}" r="7" fill="#5E8C5A"/><rect x="${f1(cx - 18)}" y="${f1(bot + 9)}" width="8" height="9" rx="1" fill="#B0714E"/>`;
  for (let p = 0; p < (opts.people ?? 0); p++) {
    const px = 30 + p * 52 + r() * 18;
    const py = 112 - r() * 6;
    const body = `<rect x="${f1(px - 8)}" y="${f1(py - 44)}" width="16" height="30" rx="7"/><rect x="${f1(px - 6)}" y="${f1(py - 18)}" width="5" height="18" rx="2"/><rect x="${f1(px + 1)}" y="${f1(py - 18)}" width="5" height="18" rx="2"/>`;
    s += `<g fill="#4E5D7A">${body}</g><circle cx="${f1(px)}" cy="${f1(py - 51)}" r="7" fill="#E2AE88" filter="url(#fb)"/>`;
    if (opts.tint) {
      s += `<g fill="#FF6060" fill-opacity="0.45">${body}<circle cx="${f1(px)}" cy="${f1(py - 51)}" r="7"/></g>`;
      s += `<rect x="${f1(px - 10)}" y="${f1(py - 60)}" width="20" height="61" fill="none" stroke="#FF6A5A" stroke-width="1.3"/>`;
    }
  }
  return s;
}

const TURBO = ["#30123B", "#4145AB", "#4675ED", "#39A2FC", "#1BCFD4", "#24ECA6", "#61FC6C", "#A4FC3B", "#D1E834", "#F3C63A", "#FE9B2D", "#F36315", "#D93806", "#B11901", "#7A0403"];
const turbo = (t: number) => TURBO[Math.max(0, Math.min(TURBO.length - 1, Math.round(t * (TURBO.length - 1))))];

/** The same seeded corner as a colourised depth map (near = red, far = blue, glass = no data). */
function depthScene(seed: number): string {
  const r = rng(seed * 7919 + 17);
  const cx = 44 + r() * 72;
  const top = 16 + r() * 12;
  const bot = 62 + r() * 12;
  const quad = (pts: number[][], fill: string) => `<polygon points="${pts.map(([x, y]) => `${f1(x)},${f1(y)}`).join(" ")}" fill="${fill}"/>`;
  const id = `d${seed}`;
  let s = `<defs><linearGradient id="${id}l" x1="0" x2="1"><stop offset="0" stop-color="${turbo(0.62)}"/><stop offset="1" stop-color="${turbo(0.18)}"/></linearGradient>`
    + `<linearGradient id="${id}r" x1="0" x2="1"><stop offset="0" stop-color="${turbo(0.18)}"/><stop offset="1" stop-color="${turbo(0.55)}"/></linearGradient>`
    + `<linearGradient id="${id}f" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="${turbo(1)}"/><stop offset="0.35" stop-color="${turbo(0.82)}"/><stop offset="0.7" stop-color="${turbo(0.55)}"/><stop offset="1" stop-color="${turbo(0.3)}"/></linearGradient>`
    + `<linearGradient id="${id}c" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${turbo(0.42)}"/><stop offset="1" stop-color="${turbo(0.12)}"/></linearGradient></defs>`;
  s += quad([[0, 0], [160, 0], [160, 6], [cx, top], [0, 4]], `url(#${id}c)`);
  s += quad([[0, 4], [cx, top], [cx, bot], [0, bot + 34]], `url(#${id}l)`);
  s += quad([[cx, top], [160, 6], [160, bot + 30], [cx, bot]], `url(#${id}r)`);
  s += quad([[0, bot + 34], [cx, bot], [160, bot + 30], [160, 120], [0, 120]], `url(#${id}f)`);
  if (r() > 0.25) {
    const a = 0.12 + r() * 0.35;
    const yt = (u: number) => 4 + u * (top - 4);
    const yb = (u: number) => bot + 34 - 34 * u;
    const P = (u: number, v: number) => [u * cx, yt(u) + v * (yb(u) - yt(u))];
    s += quad([P(a, 0.2), P(a + 0.3, 0.2), P(a + 0.3, 0.62), P(a, 0.62)], BG);
  }
  const dx = cx + 8 + r() * 26;
  const dy = bot + 10 + r() * 10;
  s += `<rect x="${f1(dx)}" y="${f1(dy)}" width="58" height="26" rx="2" fill="${turbo(0.68)}"/>`;
  return s;
}

const nest = (x: number, y: number, w: number, h: number, inner: string) =>
  `<svg x="${f1(x)}" y="${f1(y)}" width="${f1(w)}" height="${f1(h)}" viewBox="0 0 160 120" preserveAspectRatio="xMidYMid slice">${inner}</svg>`;

/** Contact sheet like backend lab.contact_sheet: 1024 px wide, captions, optional 0-1 sharpness bars. */
function contactSheet(seeds: number[], captions: string[], bars?: number[]): { url: string; width: number; height: number } {
  const n = seeds.length;
  const cols = n <= 4 ? n : n <= 12 ? 4 : 6;
  const rows = Math.ceil(n / cols);
  const gap = 4;
  const tw = Math.floor((1024 - gap * (cols + 1)) / cols);
  const th = Math.round(tw * 0.75);
  const barH = bars ? 7 : 0;
  const height = gap + rows * (th + barH + gap);
  let body = "";
  seeds.forEach((seed, k) => {
    const x0 = gap + (k % cols) * (tw + gap);
    const y0 = gap + Math.floor(k / cols) * (th + barH + gap);
    body += nest(x0, y0, tw, th, roomScene(seed));
    if (bars) {
      const v = Math.max(0, Math.min(1, bars[k] ?? 0));
      const c = v >= 0.5 ? "#78D782" : v >= 0.25 ? "#FFAF46" : "#F56460";
      body += `<rect x="${x0}" y="${y0 + th + 2}" width="${tw}" height="5" fill="${PANEL}"/><rect x="${x0}" y="${y0 + th + 2}" width="${f1(Math.max(1, tw * v))}" height="5" fill="${c}"/>`;
    }
    body += caption(x0 + 5, y0 + 15, captions[k] ?? "");
  });
  return { url: svgUrl(1024, height, body, SCENE_DEFS), width: 1024, height };
}

function maskingExample(seed: number, people: number): string {
  return svgUrl(640, 480, nest(0, 0, 640, 480, roomScene(seed, { people, tint: people > 0 })), SCENE_DEFS);
}

function depthMap(seed: number): string {
  return svgUrl(480, 360, nest(0, 0, 480, 360, depthScene(seed)));
}

/** Two frames side by side with feature-match lines (green: agree with one camera motion, red: rejected). */
function matchesImage(seed: number, inliers: number, outliers: number): string {
  const r = rng(seed);
  let lines = "";
  const pair = (good: boolean) => {
    const x = 40 + r() * 400;
    const y = 30 + r() * 300;
    const x2 = good ? x - 64 + (r() - 0.5) * 10 : 40 + r() * 400;
    const y2 = good ? y + 6 + (r() - 0.5) * 10 : 30 + r() * 300;
    const c = good ? "#78D782" : "#F56460";
    lines += `<line x1="${f1(x)}" y1="${f1(y)}" x2="${f1(x2 + 488)}" y2="${f1(y2)}" stroke="${c}" stroke-width="1" stroke-opacity="0.85"/>`
      + `<circle cx="${f1(x)}" cy="${f1(y)}" r="2.6" fill="${c}"/><circle cx="${f1(x2 + 488)}" cy="${f1(y2)}" r="2.6" fill="${c}"/>`;
  };
  for (let i = 0; i < outliers; i++) pair(false);
  for (let i = 0; i < inliers; i++) pair(true);
  const frames = `<g opacity="0.8">${nest(0, 0, 480, 360, roomScene(seed))}${nest(488, 0, 480, 360, roomScene(seed + 1))}</g>`;
  return svgUrl(968, 360, frames + lines, SCENE_DEFS);
}

// ------------------------------------------------------------------------------------------- the room
const ROOM = { w: 6.2, d: 4.8, h: 2.62 };

const PLAN: PlanData = {
  outline: [[0, 0], [6.2, 0], [6.2, 4.8], [0, 4.8]],
  walls: [
    { id: "wall_s", a: [0, -0.075], b: [6.2, -0.075], thickness: 0.15, height: 2.62, kind: "wall", confidence: 0.97 },
    { id: "wall_e", a: [6.275, 0], b: [6.275, 4.8], thickness: 0.15, height: 2.62, kind: "wall", confidence: 0.96 },
    { id: "wall_n", a: [6.2, 4.875], b: [0, 4.875], thickness: 0.15, height: 2.62, kind: "wall", confidence: 0.98 },
    { id: "wall_w", a: [-0.075, 4.8], b: [-0.075, 0], thickness: 0.15, height: 2.62, kind: "wall", confidence: 0.95 },
  ],
  openings: [
    { id: "open_door", wall_id: "wall_s", kind: "door", offset: 1.35, width: 0.9, height: 2.05, sill: 0, a: [0.9, -0.075], b: [1.8, -0.075] },
    { id: "open_win1", wall_id: "wall_e", kind: "window", offset: 1.9, width: 1.4, height: 1.3, sill: 0.9, a: [6.275, 1.2], b: [6.275, 2.6] },
    { id: "open_win2", wall_id: "wall_n", kind: "window", offset: 3.0, width: 1.6, height: 1.3, sill: 0.9, a: [4.0, 4.875], b: [2.4, 4.875] },
  ],
  columns: [],
  ceiling_height: 2.62,
  ceiling_measured: true,
  outline_from: "walls",
  cameras: [],
};

const OBJECTS: LabObject[] = [
  { key: "obj_desk1", category: "desk", label: "Desk", center: [1.6, 4.3], elevation: 0, size: [1.6, 0.8, 0.74], rotation: 0, confidence: 0.62, size_confidence: 0.91, source: "geometry" },
  { key: "obj_desk2", category: "desk", label: "Desk", center: [3.9, 4.3], elevation: 0, size: [1.4, 0.8, 0.74], rotation: 0, confidence: 0.58, size_confidence: 0.9, source: "geometry" },
  { key: "obj_desk3", category: "desk", label: "Desk", center: [4.7, 1.6], elevation: 0, size: [1.6, 0.9, 0.74], rotation: Math.PI / 2, confidence: 0.51, size_confidence: 0.86, source: "geometry" },
  { key: "obj_chair1", category: "chair", label: "Chair", center: [1.7, 3.5], elevation: 0, size: [0.55, 0.55, 0.92], rotation: 0.3, confidence: 0.44, size_confidence: 0.78, source: "geometry" },
  { key: "obj_chair2", category: "chair", label: "Chair", center: [4.0, 3.45], elevation: 0, size: [0.55, 0.55, 0.92], rotation: -0.2, confidence: 0.41, size_confidence: 0.74, source: "geometry" },
  { key: "obj_shelf", category: "shelf", label: "Shelf", center: [0.25, 2.2], elevation: 0, size: [0.4, 1.2, 1.86], rotation: 0, confidence: 0.39, size_confidence: 0.81, source: "geometry" },
];

/** Camera positions on a slow loop through the room (plan frame, metres). */
function loopCameras(n: number, opts: { seed: number; skip?: number[]; eye?: number; turns?: number; frame?: "plan" | "upright"; fps?: number }): TrajectoryCamera[] {
  const r = rng(opts.seed);
  const cams: TrajectoryCamera[] = [];
  const turns = opts.turns ?? 1;
  const offset: Vec3 = opts.frame === "upright" ? [-3.1, -2.4, -1.4] : [0, 0, 0];
  for (let i = 0; i < n; i++) {
    if (opts.skip?.includes(i)) continue;
    const a = (i / n) * Math.PI * 2 * turns;
    const shrink = 1 - 0.28 * (i / n);
    const x = 3.1 + Math.cos(a) * 1.85 * shrink + (r() - 0.5) * 0.12;
    const y = 2.35 + Math.sin(a) * 1.25 * shrink + (r() - 0.5) * 0.12;
    const z = (opts.eye ?? 1.38) + (r() - 0.5) * 0.08;
    const look = a + Math.PI / 2 + 0.9 + (r() - 0.5) * 0.6; // tangent, turned towards the walls
    const pitch = -0.12 + (r() - 0.5) * 0.12;
    const d: Vec3 = [f3(Math.cos(look) * Math.cos(pitch)), f3(Math.sin(look) * Math.cos(pitch)), f3(Math.sin(pitch))];
    cams.push({ i, t: opts.fps ? f3(i / opts.fps) : 0, p: [f3(x + offset[0]), f3(y + offset[1]), f3(z + offset[2])], d });
  }
  return cams;
}

function trajectory(cams: TrajectoryCamera[], method: string, frame: "plan" | "upright", metric: boolean): TrajectoryData {
  return { cameras: cams, method, frame, up: "z", units: frame === "plan" || metric ? "m" : "relative" };
}

function floorHistogram(seed: number, ceiling: number | null): HistogramChartData {
  const r = rng(seed);
  const bin = 0.02;
  const origin = -0.12;
  const top = (ceiling ?? 2.2) + 0.12;
  const n = Math.round((top - origin) / bin);
  const values: number[] = [];
  for (let i = 0; i < n; i++) {
    const z = origin + (i + 0.5) * bin;
    let v = r() < 0.35 ? Math.round(r() * 6) : 0;
    const peak = (c: number, h: number, w: number) => (Math.abs(z - c) < w ? Math.round(h * (1 - Math.abs(z - c) / w) * (0.85 + r() * 0.3)) : 0);
    v += peak(0, 26000, 0.035) + peak(0.74, 1500, 0.035) + peak(0.46, 160, 0.03) + peak(1.86, 70, 0.03);
    if (ceiling) v += peak(ceiling, 11000, 0.035);
    values.push(v);
  }
  return {
    type: "histogram", bin_m: bin, values, origin_m: origin, marks: { floor: 0, ceiling },
    unit: "m", x_label: "height above the floor (m)", y_label: "points on horizontal surfaces",
  };
}

// ------------------------------------------------------------------------------------------- the point cloud
let cloudUrl: { url: string; count: number } | null = null;

/** A coloured cloud of the office (floor, walls with door and windows, ceiling, desks, chairs, shelf), memoised. */
export function mockCloud(): { url: string; count: number } {
  if (cloudUrl) return cloudUrl;
  const r = rng(424242);
  const P: number[] = [];
  const C: number[] = [];
  const jitter = (c: number, k = 14) => c + (r() - 0.5) * k;
  const add = (x: number, y: number, z: number, rgb: [number, number, number], k = 14) => {
    P.push(f3(x), f3(y), f3(z));
    C.push(jitter(rgb[0], k), jitter(rgb[1], k), jitter(rgb[2], k));
  };
  const inOpening = (wall: "s" | "e" | "n" | "w", u: number, z: number) =>
    (wall === "s" && u > 0.9 && u < 1.8 && z < 2.05)
    || (wall === "e" && u > 1.2 && u < 2.6 && z > 0.9 && z < 2.2)
    || (wall === "n" && u > 2.4 && u < 4.0 && z > 0.9 && z < 2.2);
  for (let i = 0; i < 12000; i++) {
    const x = r() * ROOM.w;
    const y = r() * ROOM.d;
    const plank = Math.floor(x / 0.18) % 2 ? 10 : -6;
    add(x, y, (r() - 0.5) * 0.01, [150 + plank, 112 + plank, 80], 18);
  }
  const walls: ["s" | "e" | "n" | "w", number][] = [["s", ROOM.w], ["e", ROOM.d], ["n", ROOM.w], ["w", ROOM.d]];
  for (const [wall, len] of walls) {
    for (let i = 0; i < 3300; i++) {
      const u = r() * len;
      const z = r() * ROOM.h;
      if (inOpening(wall, u, z)) {
        if (wall !== "s" && r() < 0.35) {
          const [x, y] = wall === "e" ? [ROOM.w + 0.02, u] : [u, ROOM.d + 0.02];
          add(x, y, z, [196, 226, 240], 10);
        }
        continue;
      }
      const shade = z < 0.1 ? [120, 104, 92] as [number, number, number] : [226 - z * 6, 214 - z * 6, 196 - z * 4] as [number, number, number];
      const [x, y] = wall === "s" ? [u, 0] : wall === "e" ? [ROOM.w, u] : wall === "n" ? [u, ROOM.d] : [0, u];
      add(x, y, z, shade, 12);
    }
  }
  for (let i = 0; i < 2600; i++) add(r() * ROOM.w, r() * ROOM.d, ROOM.h + (r() - 0.5) * 0.01, [238, 234, 228], 8);
  const box = (cx: number, cy: number, w: number, d: number, h: number, rot: number, top: [number, number, number], side: [number, number, number], n: number) => {
    const c = Math.cos(rot);
    const s = Math.sin(rot);
    for (let i = 0; i < n; i++) {
      const face = r();
      let lx = (r() - 0.5) * w;
      let ly = (r() - 0.5) * d;
      let z = h;
      let col = top;
      if (face > 0.55) {
        z = r() * h;
        col = side;
        if (r() < 0.5) lx = Math.sign(lx || 1) * w / 2;
        else ly = Math.sign(ly || 1) * d / 2;
      }
      add(cx + lx * c - ly * s, cy + lx * s + ly * c, z, col, 16);
    }
  };
  for (const o of OBJECTS) {
    const [w, d, h] = o.size;
    if (o.category === "desk") box(o.center[0], o.center[1], w, d, h, o.rotation ?? 0, [168, 124, 88], [118, 86, 62], 1500);
    else if (o.category === "chair") box(o.center[0], o.center[1], w, d, h * 0.5, o.rotation ?? 0, [70, 82, 104], [52, 60, 78], 600);
    else box(o.center[0], o.center[1], w, d, h, o.rotation ?? 0, [182, 140, 96], [150, 112, 78], 1400);
  }
  for (const o of OBJECTS.filter((x) => x.category === "desk")) box(o.center[0], o.center[1] + 0.12, 0.6, 0.06, 0.4, 0, [40, 44, 54], [34, 38, 46], 160);
  const bytes = plyBytes({ positions: P, colors: C });
  cloudUrl = { url: `data:application/octet-stream;base64,${toBase64(bytes)}`, count: P.length / 3 };
  return cloudUrl;
}

// ------------------------------------------------------------------------------------------- top-down pictures
function topdown(objects: LabObject[] | null, cams: Vec2[]): { url: string; width: number; height: number; m_per_px: number; origin: Vec2 } {
  const m = 0.02;
  const pad = 0.4;
  const x0 = -pad;
  const y1 = ROOM.d + pad;
  const W = Math.ceil((ROOM.w + 2 * pad) / m);
  const H = Math.ceil((ROOM.d + 2 * pad) / m);
  const X = (x: number) => f1((x - x0) / m);
  const Y = (y: number) => f1((y1 - y) / m);
  const r = rng(99);
  let s = `<rect x="${X(0)}" y="${Y(ROOM.d)}" width="${f1(ROOM.w / m)}" height="${f1(ROOM.d / m)}" fill="#3E4A56"/>`;
  for (let i = 0; i < 900; i++) {
    const x = r() * ROOM.w;
    const y = r() * ROOM.d;
    s += `<rect x="${X(x)}" y="${Y(y)}" width="2" height="2" fill="#56677A" opacity="${f1(0.3 + r() * 0.5)}"/>`;
  }
  for (const o of OBJECTS) {
    s += `<rect x="${X(o.center[0] - o.size[0] / 2)}" y="${Y(o.center[1] + o.size[1] / 2)}" width="${f1(o.size[0] / m)}" height="${f1(o.size[1] / m)}" fill="#FFD696" opacity="0.32" transform="rotate(${f1((-(o.rotation ?? 0) * 180) / Math.PI)} ${X(o.center[0])} ${Y(o.center[1])})"/>`;
  }
  s += `<polygon points="${PLAN.outline.map(([x, y]) => `${X(x)},${Y(y)}`).join(" ")}" fill="none" stroke="#FFE26E" stroke-width="2"/>`;
  for (const w of PLAN.walls) s += `<line x1="${X(w.a[0])}" y1="${Y(w.a[1])}" x2="${X(w.b[0])}" y2="${Y(w.b[1])}" stroke="#D2CDCD" stroke-width="7.5" stroke-linecap="round"/>`;
  for (const o of PLAN.openings) {
    const c = o.kind === "door" ? "#FF8060" : "#78CDF5";
    s += `<line x1="${X(o.a![0])}" y1="${Y(o.a![1])}" x2="${X(o.b![0])}" y2="${Y(o.b![1])}" stroke="${c}" stroke-width="11" stroke-linecap="round"/>`;
  }
  if (cams.length) {
    s += `<polyline points="${cams.map(([x, y]) => `${X(x)},${Y(y)}`).join(" ")}" fill="none" stroke="#D2A0EB" stroke-width="1.2"/>`;
    for (const [x, y] of cams) s += `<circle cx="${X(x)}" cy="${Y(y)}" r="2" fill="#D2A0EB"/>`;
    s += `<circle cx="${X(cams[0][0])}" cy="${Y(cams[0][1])}" r="6" fill="none" stroke="#D2A0EB" stroke-width="2"/>`;
  }
  for (const o of objects ?? []) {
    const pts = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([a, b]) => {
      const lx = (a * o.size[0]) / 2;
      const ly = (b * o.size[1]) / 2;
      const c = Math.cos(o.rotation ?? 0);
      const sn = Math.sin(o.rotation ?? 0);
      return `${X(o.center[0] + lx * c - ly * sn)},${Y(o.center[1] + lx * sn + ly * c)}`;
    });
    s += `<polygon points="${pts.join(" ")}" fill="none" stroke="#FF78A0" stroke-width="2"/>`;
    s += caption(X(o.center[0]) - 16, Y(o.center[1]) + 4, o.category, 10);
  }
  s += `<line x1="14" y1="${H - 16}" x2="${14 + 50}" y2="${H - 16}" stroke="${TEXT}" stroke-width="2"/>` + caption(72, H - 11, "1 m", 11);
  return { url: svgUrl(W, H, s), width: W, height: H, m_per_px: m, origin: [x0, y1] };
}

// ------------------------------------------------------------------------------------------- runs
interface StageDef {
  duration: number;
  summary: string;
  metrics: Record<string, unknown>;
  verdict: LabStageVerdict | null;
  notes?: string[];
  artifacts?: LabArtifact[];
  status?: "done" | "failed" | "skipped";
}

interface RunDef {
  id: string;
  kind: string;
  input: LabInput;
  stages: Partial<Record<LabStageName, StageDef>>;
  verdict: LabVerdict;
  quality: Record<string, unknown>;
  twin: boolean;
  capabilities: LabCapabilities;
  /** Job messages while a stage runs (processing state). */
  messages?: Partial<Record<LabStageName, string>>;
}

const key = (run: string, stage: string, name: string, ext: string) => `scans/mock-${run}/lab/${stage}/${name}.${ext}`;

type Pic = { url: string; width: number; height: number; m_per_px?: number; origin?: Vec2 };

function img(run: string, stage: string, name: string, label: string, pic: Pic | string, size?: [number, number], extra?: Partial<LabArtifact>): LabArtifact {
  const { url, width, height, ...meta }: Pic = typeof pic === "string" ? { url: pic, width: size?.[0] ?? 640, height: size?.[1] ?? 480 } : pic;
  return { kind: "image", key: key(run, stage, name, "jpg"), label, width, height, count: null, url, ...meta, ...extra };
}

function json(run: string, stage: string, name: string, label: string, data: unknown, kind: LabArtifact["kind"] = "json", extra?: Partial<LabArtifact>): LabArtifact {
  const count = kind === "trajectory" ? (data as TrajectoryData).cameras.length : Array.isArray(data) ? data.length : null;
  return { kind, key: key(run, stage, name, "json"), label, width: null, height: null, count, url: jsonUrl(data), ...extra };
}

function points(run: string, label: string, frame: "plan" | "upright"): LabArtifact {
  const c = mockCloud();
  return { kind: "points", key: key(run, "fusion", "cloud", "ply"), label, width: null, height: null, count: c.count, url: c.url, frame, up: "z" };
}

const CAPS: LabCapabilities = { sfm_cpu: true, mono_depth: true, person_detector: "yolox-s", face_blur: true };
const files = (names: string[], size: (i: number) => number) => names.map((name, i) => ({ name, size: size(i) }));
const photoNames = (n: number, ext = "jpg") => Array.from({ length: n }, (_, i) => `photo_${String(i + 1).padStart(4, "0")}.${ext}`);
const SAMPLE = {
  id: "tum-office-photos", title: "TUM office — 38 photos of a real room", licence: "CC BY 4.0",
  attribution: "TUM RGB-D benchmark, sequence freiburg1_room (Sturm et al., IROS 2012)",
  source_url: "https://cvg.cit.tum.de/data/datasets/rgbd-dataset",
};

function photoRun(): RunDef {
  const run = "works";
  const n = 38;
  const cams = loopCameras(n, { seed: 7, skip: [7, 23] });
  const camsXY = cams.map((c) => [c.p[0], c.p[1]] as Vec2);
  const facts: ScaleFacts = {
    scale_source: "prior", factor: 1.04, prescale: 0.912, camera_height_target_m: 1.35, median_camera_height_m: 1.38,
    ceiling_height_m: 2.62, up: "cameras (mean down axis)", yaw_deg: 3.2, manhattan_strength: 9.4,
  };
  const sheet = contactSheet(Array.from({ length: 24 }, (_, i) => 100 + Math.round((i * (n - 1)) / 23)), Array.from({ length: 24 }, (_, i) => `#${Math.round((i * (n - 1)) / 23) + 1}`));
  const kept = Array.from({ length: n }, (_, i) => i).filter((i) => i !== 7 && i !== 23);
  const kfSheet = contactSheet(kept.map((i) => 100 + i), kept.map((i) => `#${i + 1}`), kept.map((i) => 0.35 + ((i * 37) % 60) / 100));
  const warnings = [
    { code: "scale", message: "The scale is estimated automatically (±5% or worse)", hint: "Enter one tape-measured distance in review (±2%), or use a printed ArUco marker." },
    { code: "no_depth", message: "The 3D comes from the images alone (no depth sensor); dimensions are approximate", hint: "Enter one tape-measured distance in review, or capture with a LiDAR phone." },
  ];
  const verdict: LabVerdict = {
    level: "works", headline: "It works: your room is now a 3D twin", score: 77,
    reasons: [
      "3D twin built from 36 photos with structure-from-motion on the CPU (OpenCV)", "Real-world scale from the typical camera height",
      "Room outline traced from the walls", "6 pieces of furniture detected", ...warnings.map((w) => w.message),
      "Camera path within 6.8 cm of motion-capture ground truth",
    ],
    next_steps: ["Open the twin in review, confirm the furniture and publish it.", ...warnings.map((w) => w.hint)],
  };
  return {
    id: run, kind: "photo_set", twin: true, capabilities: CAPS, verdict,
    input: {
      kind: "photo_set", files: files(photoNames(n), (i) => 88_000 + ((i * 7919) % 21_000)), bytes: 3_712_448,
      photos: photoNames(n).map((name) => ({ name, width: 640, height: 480, f35: null })), capture_hints: { source: "sample" }, sample: SAMPLE,
    },
    quality: { score: 77, warnings, ground_truth: { ate_rmse_m: 0.068, ate_median_m: 0.052, scale_error_pct: 3.4, frames: 36 } },
    stages: {
      ingest: { duration: 0.6, summary: "38 photos · 640×480", metrics: { photos: 38, megapixels: 0.3, with_focal: 0 }, verdict: "good",
        artifacts: [img(run, "ingest", "input_sheet", "24 of your 38 photos", sheet), json(run, "ingest", "input", "Input summary", { kind: "photo_set", poses: false, depth: false, depth_source: null, device: null, capture_hints: { source: "sample" }, photos: 38, files: photoNames(n) })] },
      keyframes: { duration: 2.4, summary: "36 of 38 photos usable", metrics: { kept: 36, analysed: 38, blurry_rejected: 2, dark: 0, median_sharpness: 612.4 }, verdict: "good",
        notes: ["2 badly blurred photos skipped.", "38 photos without a focal length: assumed a typical phone main camera (66° field of view)."],
        artifacts: [img(run, "keyframes", "sheet", "Usable photos (bar = sharpness)", kfSheet)] },
      masking: { duration: 3.9, summary: "People in 2 of 36 photos · masked with yolox-s · faces blurred (YuNet)", metrics: { frames_with_people: 2, frames: 36, detector: "yolox-s", face_blur: true }, verdict: "good",
        artifacts: [img(run, "masking", "example_1", "Photo 12: 1 person masked", maskingExample(112, 1)), img(run, "masking", "example_2", "Photo 13: 2 people masked", maskingExample(113, 2)), img(run, "masking", "example_3", "Photo 27: nobody found", maskingExample(127, 0))] },
      reconstruction: { duration: 48.2, summary: "36 camera positions of 38 · structure-from-motion on the CPU (OpenCV) · dense depth",
        metrics: { method: "sfm_cpu", views: 36, dense: true, world: "arbitrary", metric: false, scale_source: "unknown", sparse_points: 18342, registered: 36, total: 38, points: 18342, reproj_rms_px: 0.71, focal_px: 525, pairs_verified: 214, prescale: 0.912, method_detail: "incremental SfM + plane-sweep stereo", match_inliers: 412, matches: 506 },
        verdict: "ok",
        artifacts: [
          json(run, "reconstruction", "trajectory", "Camera path", trajectory(cams, "sfm_cpu", "plan", true), "trajectory"),
          ...[3, 12, 21, 30].map((i, j) => img(run, "reconstruction", `depth_${j + 1}`, `Depth, photo ${i} (0.6–4.8 m)`, depthMap(100 + i), [480, 360])),
          img(run, "reconstruction", "matches", "Feature matches: 412 of 506 agree with one camera motion", matchesImage(118, 70, 12), [968, 360]),
        ] },
      fusion: { duration: 6.8, summary: "412,880 points fused from the depth maps", metrics: { points: 412880, analysis_points: 96512, dense: true }, verdict: "good", artifacts: [points(run, "Point cloud", "plan")] },
      scale: { duration: 0.9, summary: "Scale from the typical camera height (1.35 m) · ceiling 2.62 m", metrics: { source: "prior", factor: 1.04, camera_height_m: 1.38, ceiling_m: 2.62 }, verdict: "weak",
        notes: ["Assumes the camera was held at a typical height; enter one tape-measured distance in review for ±2 %."],
        artifacts: [json(run, "scale", "floor_histogram", "Heights of horizontal surfaces (floor, tables, ceiling)", floorHistogram(5, 2.62), "chart"), json(run, "scale", "facts", "Scale facts", facts)] },
      structure: { duration: 4.1, summary: "4 walls · 1 door · 2 windows · ceiling 2.62 m", metrics: { walls: 4, doors: 1, windows: 2, openings: 0, outline_from: "walls", floor_area_m2: 29.76, ceiling_m: 2.62 }, verdict: "good",
        artifacts: [img(run, "structure", "topdown", "Top-down view: outline, walls, doors (coral), windows (blue)", topdown(null, camsXY), undefined, { frame: "plan", flip_y: true }), json(run, "structure", "plan", "Floor plan", { ...PLAN, cameras: camsXY }, "plan")] },
      objects: { duration: 2.7, summary: "6 objects · 3 desk, 2 chair, 1 shelf · 88% of the floor seen", metrics: { objects: 6, by_category: { desk: 3, chair: 2, shelf: 1 }, floor_coverage: 0.88 }, verdict: "good",
        artifacts: [img(run, "objects", "topdown", "Detected furniture (top view)", topdown(OBJECTS, []), undefined, { frame: "plan", flip_y: true }), json(run, "objects", "objects", "Detected objects", OBJECTS)] },
      assets: { duration: 9.5, summary: "points.ply 5.2 MB · mesh.ply 9.9 MB · splat_web.splat 11.2 MB · splat_noceiling.splat 9.5 MB", metrics: { files: 4, bytes: 35_903_820 }, verdict: "good",
        artifacts: [json(run, "assets", "sizes", "Twin files", { files: [{ name: "points.ply", asset: "points", bytes: 5_242_095 }, { name: "mesh.ply", asset: "mesh", bytes: 9_959_421 }, { name: "splat_web.splat", asset: "splat_web", bytes: 11_182_752 }, { name: "splat_noceiling.splat", asset: "splat_noceiling", bytes: 9_519_552 }], splat: { kind: "points", count: 349_461 }, photoreal_training: false })] },
      review: { duration: 0.3, summary: "Quality score 77 / 100 · 2 warnings", metrics: { score: 77, warnings: ["scale", "no_depth"] }, verdict: "good", notes: warnings.map((w) => w.message),
        artifacts: [json(run, "review", "report", "Quality report", { score: 77, keyframes: 36, reconstruction: { method: "sfm_cpu", fallbacks_tried: [] }, scale: { source: "prior", factor: 1.04 }, coverage: 0.88, outline_from: "walls", objects: 6, unmatched: 0, warnings, verdict })] },
    },
  };
}

function videoRun(): RunDef {
  const run = "partial";
  const cams = loopCameras(64, { seed: 21, skip: [5, 31, 60], fps: 64 / 48 });
  const camsXY = cams.map((c) => [c.p[0], c.p[1]] as Vec2);
  const warnings = [
    { code: "coverage", message: "Only 74% of the floor was seen", hint: "Walk a second loop and cover the corners." },
    { code: "outline", message: "The room outline was inferred from partial evidence", hint: "Check the walls in review; scan the full perimeter including the top of the walls." },
    { code: "scale", message: "The scale is estimated automatically (±5% or worse)", hint: "Enter one tape-measured distance in review (±2%), or use a printed ArUco marker." },
    { code: "no_depth", message: "The 3D comes from the images alone (no depth sensor); dimensions are approximate", hint: "Enter one tape-measured distance in review, or capture with a LiDAR phone." },
  ];
  const verdict: LabVerdict = {
    level: "partial", headline: "Partly there: the twin is ready but needs a few checks", score: 54,
    reasons: ["3D twin built from 61 keyframes with structure-from-motion on the CPU (OpenCV)", "Real-world scale from the typical camera height",
      "Room outline inferred from partial evidence (wall lines)", "4 pieces of furniture detected", warnings[0].message, warnings[2].message, warnings[3].message],
    next_steps: ["Open the twin in review and check the walls and furniture before publishing.", ...warnings.map((w) => w.hint),
      "Walk slowly around the room twice (about 0.5 m/s), keeping the camera level and turning gently."],
  };
  const times = Array.from({ length: 12 }, (_, i) => i * 4);
  const plan: PlanData = { ...PLAN, walls: PLAN.walls.slice(0, 3), openings: PLAN.openings.slice(0, 2), outline_from: "wall_lines", ceiling_measured: false, ceiling_height: 2.71, cameras: camsXY };
  return {
    id: run, kind: "video_upload", twin: true, capabilities: { ...CAPS, person_detector: null }, verdict,
    input: { kind: "video_upload", files: [{ name: "video.mp4", size: 84_211_302 }], bytes: 84_211_302, video: { width: 1280, height: 720, fps: 30, frames: 1440, duration_s: 48 } },
    quality: { score: 54, warnings },
    stages: {
      ingest: { duration: 1.2, summary: "Video 1280×720 · 48 s · 30 fps", metrics: { width: 1280, height: 720, fps: 30, frames: 1440, duration_s: 48, poses: false, depth: false }, verdict: "good",
        notes: ["No device poses: camera positions are recovered from the images alone."],
        artifacts: [img(run, "ingest", "input_sheet", "Frames from your video", contactSheet(times.map((t) => 300 + t), times.map((t) => `0:${String(t).padStart(2, "0")}`)))] },
      keyframes: { duration: 11.6, summary: "64 of 412 frames kept", metrics: { kept: 64, analysed: 412, blurry_rejected: 31, dark: 0, median_sharpness: 188.3 }, verdict: "good",
        notes: ["31 motion-blurred stretches of the video skipped."],
        artifacts: [img(run, "keyframes", "sheet", "Kept frames (bar = sharpness)", contactSheet(Array.from({ length: 40 }, (_, i) => 300 + i), Array.from({ length: 40 }, (_, i) => `#${i * 10}`), Array.from({ length: 40 }, (_, i) => 0.2 + ((i * 53) % 80) / 100)))] },
      masking: { duration: 2.2, summary: "Faces blurred; no person detector to mask whole people · faces blurred (YuNet)", metrics: { frames_with_people: 0, frames: 64, detector: null, face_blur: true }, verdict: "weak",
        notes: ["Without a person detector, people walking by can leave ghosts in the 3D model."],
        artifacts: [img(run, "masking", "example_1", "Frame #120: faces blurred", maskingExample(320, 1)), img(run, "masking", "example_2", "Frame #640: faces blurred", maskingExample(330, 0))] },
      reconstruction: { duration: 131.4, summary: "61 camera positions of 64 · structure-from-motion on the CPU (OpenCV) · dense depth",
        metrics: { method: "sfm_cpu", views: 61, dense: true, world: "arbitrary", metric: false, scale_source: "unknown", sparse_points: 9120, registered: 61, total: 64, reproj_rms_px: 1.12, focal_px: 1046, pairs_verified: 388, prescale: 1.31, match_inliers: 286, matches: 431 },
        verdict: "ok", notes: ["Tried first: colmap: the COLMAP binary is not installed"],
        artifacts: [json(run, "reconstruction", "trajectory", "Camera path", trajectory(cams, "sfm_cpu", "plan", true), "trajectory"),
          ...[8, 24, 40, 56].map((i, j) => img(run, "reconstruction", `depth_${j + 1}`, `Depth, frame #${i * 6} (0.8–5.6 m)`, depthMap(300 + i), [480, 360])),
          img(run, "reconstruction", "matches", "Feature matches: 286 of 431 agree with one camera motion", matchesImage(331, 52, 22), [968, 360])] },
      fusion: { duration: 9.3, summary: "186,204 points fused from the depth maps", metrics: { points: 186204, analysis_points: 61311, dense: true }, verdict: "ok", artifacts: [points(run, "Point cloud", "plan")] },
      scale: { duration: 0.8, summary: "Scale from the typical camera height (1.35 m) · ceiling not seen", metrics: { source: "prior", factor: 0.97, camera_height_m: 1.36, ceiling_m: null }, verdict: "weak",
        notes: ["Assumes the camera was held at a typical height; enter one tape-measured distance in review for ±2 %."],
        artifacts: [json(run, "scale", "floor_histogram", "Heights of horizontal surfaces (floor, tables, ceiling)", floorHistogram(9, null), "chart"), json(run, "scale", "facts", "Scale facts", { scale_source: "prior", factor: 0.97, prescale: 1.31, camera_height_target_m: 1.35, median_camera_height_m: 1.36, ceiling_height_m: null, up: "cameras (mean down axis)", yaw_deg: -7.9, manhattan_strength: 5.1 })] },
      structure: { duration: 5.2, summary: "3 walls · 1 door · 1 window · ceiling 2.71 m (estimated)", metrics: { walls: 3, doors: 1, windows: 1, openings: 0, outline_from: "wall_lines", floor_area_m2: 29.76, ceiling_m: 2.71 }, verdict: "ok",
        notes: ["Outline inferred from wall lines: some walls were not seen clearly."],
        artifacts: [img(run, "structure", "topdown", "Top-down view: outline, walls, doors (coral), windows (blue)", topdown(null, camsXY), undefined, { frame: "plan", flip_y: true }), json(run, "structure", "plan", "Floor plan", plan, "plan")] },
      objects: { duration: 3.1, summary: "4 objects · 2 desk, 2 chair · 74% of the floor seen", metrics: { objects: 4, by_category: { desk: 2, chair: 2 }, floor_coverage: 0.74 }, verdict: "ok",
        artifacts: [json(run, "objects", "objects", "Detected objects", OBJECTS.filter((o) => o.key !== "obj_shelf" && o.key !== "obj_desk3"))] },
      assets: { duration: 7.9, summary: "points.ply 2.4 MB · mesh.ply 5.1 MB · splat_web.splat 6.0 MB", metrics: { files: 3, bytes: 13_480_112 }, verdict: "good",
        artifacts: [json(run, "assets", "sizes", "Twin files", { files: [{ name: "points.ply", asset: "points", bytes: 2_402_311 }, { name: "mesh.ply", asset: "mesh", bytes: 5_088_640 }, { name: "splat_web.splat", asset: "splat_web", bytes: 5_989_161 }], photoreal_training: false })] },
      review: { duration: 0.4, summary: "Quality score 54 / 100 · 4 warnings", metrics: { score: 54, warnings: warnings.map((w) => w.code) }, verdict: "ok", notes: warnings.map((w) => w.message),
        artifacts: [json(run, "review", "report", "Quality report", { score: 54, warnings, verdict })] },
    },
  };
}

function fewPhotosRun(): RunDef {
  const run = "failed";
  const verdict: LabVerdict = {
    level: "failed", headline: "Not enough overlap between photos", score: 0,
    reasons: ["Stopped at “Finding camera positions & depth”", "sfm_cpu: only 2 of 6 photos could be placed (need 3)", "mono: the single-view depth model is not installed"],
    next_steps: ["Take 20–60 photos while walking around the room; each photo should share about two-thirds of its view with the next one.",
      "Keep the camera upright at chest height, do not zoom, and include the floor and the tops of the walls."],
  };
  return {
    id: run, kind: "photo_set", twin: false, capabilities: { ...CAPS, mono_depth: false }, verdict,
    input: { kind: "photo_set", files: files(photoNames(6), (i) => 3_100_000 + i * 120_000), bytes: 20_412_008, photos: photoNames(6).map((name) => ({ name, width: 4032, height: 3024, f35: 26 })) },
    quality: {},
    stages: {
      ingest: { duration: 1.8, summary: "6 photos · 4032×3024", metrics: { photos: 6, megapixels: 12.2, with_focal: 6 }, verdict: "weak",
        notes: ["Real multi-view 3D needs about 20–60 overlapping photos; with fewer the result is an estimate."],
        artifacts: [img(run, "ingest", "input_sheet", "Your 6 photos", contactSheet([501, 517, 533, 549, 565, 581], ["#1", "#2", "#3", "#4", "#5", "#6"]))] },
      keyframes: { duration: 1.1, summary: "6 of 6 photos usable", metrics: { kept: 6, analysed: 6, blurry_rejected: 0, dark: 0, median_sharpness: 402.7 }, verdict: "weak" },
      masking: { duration: 1.4, summary: "People in 0 of 6 photos · masked with yolox-s · faces blurred (YuNet)", metrics: { frames_with_people: 0, frames: 6, detector: "yolox-s", face_blur: true }, verdict: "good" },
      reconstruction: { status: "failed", duration: 12.4, summary: "Not enough overlap between photos", metrics: { registered: 2, total: 6, match_inliers: 38, matches: 214 }, verdict: "fail",
        notes: ["Tried first: sfm_cpu: only 2 of 6 photos could be placed (need 3)", "Tried first: mono: the single-view depth model is not installed"],
        artifacts: [img(run, "reconstruction", "matches", "Feature matches: 38 of 214 agree with one camera motion", matchesImage(517, 9, 40), [968, 360])] },
    },
  };
}

function lidarRun(): RunDef {
  const run = "processing";
  const camsUp = loopCameras(84, { seed: 33, frame: "upright", turns: 1.6, eye: 1.42, fps: 84 / 41 });
  const cams = loopCameras(84, { seed: 33, turns: 1.6, eye: 1.42, fps: 84 / 41 });
  const camsXY = cams.map((c) => [c.p[0], c.p[1]] as Vec2);
  const verdict: LabVerdict = {
    level: "works", headline: "It works: your room is now a 3D twin", score: 100,
    reasons: ["3D twin built from 84 keyframes with device tracking + depth sensor", "Real-world scale from the depth sensor", "Room outline traced from the walls", "6 pieces of furniture detected"],
    next_steps: ["Open the twin in review, confirm the furniture and publish it."],
  };
  const times = Array.from({ length: 12 }, (_, i) => Math.round(i * 3.4));
  return {
    id: run, kind: "phone_capture", twin: true, capabilities: CAPS, verdict,
    input: { kind: "phone_capture", files: [{ name: "video.mov", size: 96_100_221 }, { name: "manifest.json", size: 1_204 }, { name: "frames.jsonl", size: 402_118 }, { name: "depth.zip", size: 38_220_014 }], bytes: 134_723_557,
      video: { width: 1920, height: 1440, fps: 30, frames: 1230, duration_s: 41 }, device: { model: "iPhone 15 Pro", os: "iOS 18.1", has_lidar: true, has_depth_api: true } },
    quality: { score: 100, warnings: [] },
    messages: { ingest: "reading the depth archive", keyframes: "scoring frame 288/410", masking: "frame 52/84", reconstruction: "fusing view 61/84", fusion: "fusing depth maps 47/84", scale: "levelling the room", structure: "tracing walls", objects: "clustering furniture", assets: "writing splats", review: "scoring" },
    stages: {
      ingest: { duration: 2.2, summary: "Video 1920×1440 · 41 s · 30 fps · device poses · lidar depth", metrics: { width: 1920, height: 1440, fps: 30, frames: 1230, duration_s: 41, poses: true, depth: true }, verdict: "good",
        artifacts: [img(run, "ingest", "input_sheet", "Frames from your video", contactSheet(times.map((t) => 700 + t), times.map((t) => `0:${String(t).padStart(2, "0")}`)))] },
      keyframes: { duration: 8.9, summary: "84 of 410 frames kept", metrics: { kept: 84, analysed: 410, blurry_rejected: 12, dark: 0, median_sharpness: 734.9 }, verdict: "good",
        artifacts: [img(run, "keyframes", "sheet", "Kept frames (bar = sharpness)", contactSheet(Array.from({ length: 40 }, (_, i) => 700 + i), Array.from({ length: 40 }, (_, i) => `#${i * 30}`), Array.from({ length: 40 }, (_, i) => 0.45 + ((i * 41) % 55) / 100)))] },
      masking: { duration: 5.1, summary: "People in 6 of 84 frames · masked with yolox-s · faces blurred (YuNet)", metrics: { frames_with_people: 6, frames: 84, detector: "yolox-s", face_blur: true }, verdict: "good",
        artifacts: [img(run, "masking", "example_1", "Frame #216: 1 person masked", maskingExample(716, 1)), img(run, "masking", "example_2", "Frame #246: 2 people masked", maskingExample(717, 2)), img(run, "masking", "example_3", "Frame #600: nobody found", maskingExample(718, 0))] },
      reconstruction: { duration: 14.6, summary: "84 camera positions · device tracking + depth sensor · dense depth", metrics: { method: "lidar", views: 84, dense: true, world: "ar", metric: true, scale_source: "lidar", match_inliers: 655, matches: 702 }, verdict: "good",
        artifacts: [json(run, "reconstruction", "trajectory", "Camera path", trajectory(camsUp, "lidar", "upright", true), "trajectory"),
          ...[10, 30, 50, 70].map((i, j) => img(run, "reconstruction", `depth_${j + 1}`, `Depth, frame #${i * 15} (0.4–5.9 m)`, depthMap(700 + i), [480, 360])),
          img(run, "reconstruction", "matches", "Feature matches: 655 of 702 agree with one camera motion", matchesImage(733, 80, 6), [968, 360])] },
      fusion: { duration: 7.4, summary: "1,284,551 points fused from the depth maps", metrics: { points: 1284551, analysis_points: 241_903, dense: true }, verdict: "good", artifacts: [points(run, "Point cloud", "plan")] },
      scale: { duration: 0.7, summary: "Scale from the depth sensor · ceiling 2.62 m", metrics: { source: "lidar", factor: 1, camera_height_m: 1.42, ceiling_m: 2.62 }, verdict: "good",
        artifacts: [json(run, "scale", "floor_histogram", "Heights of horizontal surfaces (floor, tables, ceiling)", floorHistogram(13, 2.62), "chart")] },
      structure: { duration: 3.6, summary: "4 walls · 1 door · 2 windows · ceiling 2.62 m", metrics: { walls: 4, doors: 1, windows: 2, openings: 0, outline_from: "walls", floor_area_m2: 29.76, ceiling_m: 2.62 }, verdict: "good",
        artifacts: [json(run, "structure", "plan", "Floor plan", { ...PLAN, cameras: camsXY }, "plan")] },
      objects: { duration: 2.2, summary: "6 objects · 3 desk, 2 chair, 1 shelf · 96% of the floor seen", metrics: { objects: 6, by_category: { desk: 3, chair: 2, shelf: 1 }, floor_coverage: 0.96 }, verdict: "good",
        artifacts: [json(run, "objects", "objects", "Detected objects", OBJECTS)] },
      assets: { duration: 12.8, summary: "points.ply 15.9 MB · mesh.ply 21.7 MB · splat_web.splat 24.1 MB", metrics: { files: 3, bytes: 61_700_412 }, verdict: "good" },
      review: { duration: 0.4, summary: "Quality score 100 / 100", metrics: { score: 100, warnings: [] }, verdict: "good" },
    },
  };
}

const RUNS: Record<LabMockState, () => RunDef> = { works: photoRun, partial: videoRun, failed: fewPhotosRun, processing: lidarRun };

function stageFrom(name: LabStageName, def: StageDef | undefined, status: LabStage["status"], startedAt: string | null): LabStage {
  const done = status === "done" || status === "failed";
  return {
    name, title: TITLES[name], status, started_at: startedAt,
    duration_s: done && def ? def.duration : null,
    summary: done && def ? def.summary : null,
    metrics: done && def ? def.metrics : {},
    verdict: done && def ? def.verdict : null,
    notes: done && def ? def.notes ?? [] : [],
    artifacts: done && def ? def.artifacts ?? [] : [],
  };
}

const iso = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

/** Share of the job's progress per stage, as in backend/app/pipeline/run.py. */
const RANGES: [number, number][] = [[0, 0.04], [0.04, 0.16], [0.16, 0.24], [0.24, 0.55], [0.55, 0.64], [0.64, 0.68], [0.68, 0.78], [0.78, 0.86], [0.86, 0.97], [0.97, 1]];

/**
 * The Lab response for a mock state. `step` (processing only, 0-10) is the index of the running stage; 10 is the
 * finished run. `now` pins the clock (tests).
 */
export function labFixture(state: LabMockState, opts: { step?: number; now?: number } = {}): LabResponse {
  const def = RUNS[state]();
  const now = opts.now ?? Date.now();
  const running = state === "processing" ? Math.max(0, Math.min(10, opts.step ?? 4)) : 10;
  const failAt = LAB_STAGE_NAMES.findIndex((n) => def.stages[n]?.status === "failed");
  const lastRun = failAt >= 0 ? failAt : running < 10 ? running : 9;
  const runningFor = 8;
  const spent = LAB_STAGE_NAMES.slice(0, lastRun + (running < 10 ? 0 : 1)).reduce((t, n) => t + (def.stages[n]?.duration ?? 0), 0);
  const start = now - (spent + (running < 10 ? runningFor : 95)) * 1000;
  let t = start;
  const stages = LAB_STAGE_NAMES.map((name, i): LabStage => {
    const sd = def.stages[name];
    let status: LabStage["status"];
    if (failAt >= 0) status = i < failAt ? "done" : i === failAt ? "failed" : "skipped";
    else status = i < running ? "done" : i === running ? "running" : "pending";
    const startedAt = status === "pending" || status === "skipped" ? null : iso(t);
    if (status === "done" || status === "failed") t += (sd?.duration ?? 0) * 1000;
    return stageFrom(name, sd, status, startedAt);
  });
  const finished = running >= 10 || failAt >= 0;
  const [lo, hi] = RANGES[Math.min(running, 9)];
  const progress = finished ? 1 : lo + (hi - lo) * 0.56;
  const runningName = !finished ? LAB_STAGE_NAMES[running] : null;
  const status = failAt >= 0 ? "failed" : finished ? "review" : "processing";
  const verdict = finished ? def.verdict : null;
  const created = start - 40_000;
  return {
    scan: {
      id: `mock-${state}`, space_id: MOCK_SPACE.id, twin_id: def.twin && finished ? "mock-twin" : null, kind: def.kind, status,
      stage: runningName ?? (failAt >= 0 ? LAB_STAGE_NAMES[failAt] : "review"), progress: f3(progress),
      quality: finished ? def.quality : { job_id: `job-${state}` },
      error: failAt >= 0 ? `${def.verdict.headline} — ${def.verdict.next_steps[0]}` : null, level_id: "L0", scale_reference: null,
      created_at: iso(created), completed_at: finished ? iso(t + 400) : null, data_deleted_at: null,
      lab_verdict: verdict ? { level: verdict.level, headline: verdict.headline, score: verdict.score } : null,
    },
    job: finished ? null : { id: `job-${state}`, status: "running", progress: f3(progress), stage: runningName, message: runningName ? def.messages?.[runningName as LabStageName] ?? null : null },
    input: def.input,
    run_id: `job-${state}`,
    started_at: iso(start),
    stages,
    verdict,
    twin_id: def.twin && finished ? "mock-twin" : null,
    capabilities: def.capabilities,
  };
}
