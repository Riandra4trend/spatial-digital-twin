import { useId, type ReactNode } from "react";

/** SVG-safe unique id prefix (React ids contain characters that url(#…) references dislike). */
function useSvgId(prefix: string) {
  return `${prefix}${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

export type ArtKind = "scan" | "video" | "photos" | "cctv";

/** Map a sample kind (rgbd_scan / video / photos / cctv) to its illustration. */
export function artKindFor(kind: string): ArtKind {
  if (kind === "cctv") return "cctv";
  if (kind === "photos") return "photos";
  if (kind === "video") return "video";
  return "scan";
}

const BACKGROUND: Record<ArtKind, [string, string]> = {
  scan: ["#6E54F5", "#3BA7F5"],
  video: ["#FF9A4D", "#FF5E8A"],
  photos: ["#FFB07A", "#9C7BFF"],
  cctv: ["#0F8F80", "#5B45E0"],
};

/** Extra CCTV backgrounds so several camera clips side by side do not look identical. */
const CCTV_BACKGROUNDS: [string, string][] = [["#0F8F80", "#5B45E0"], ["#2C6BD8", "#12A38E"], ["#7A44D8", "#E0567A"]];

/** Small stable number from a string (picks an illustration variant). */
function variantOf(seed: string | undefined): number {
  let h = 0;
  for (const ch of seed ?? "") h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return h;
}

/** Isometric projection for the scan art (x right-down, y left-down, z up). */
function iso(x: number, y: number, z = 0): [number, number] {
  return [160 + (x - y) * 19, 64 + (x + y) * 11 - z * 22];
}
const pts = (...p: [number, number, number?][]) => p.map(([x, y, z]) => iso(x, y, z).map((v) => v.toFixed(1)).join(",")).join(" ");

function IsoBox({ x, y, w, d, h }: { x: number; y: number; w: number; d: number; h: number }) {
  return (
    <g>
      <polygon points={pts([x, y + d, 0], [x + w, y + d, 0], [x + w, y + d, h], [x, y + d, h])} fillOpacity="0.28" />
      <polygon points={pts([x + w, y, 0], [x + w, y + d, 0], [x + w, y + d, h], [x + w, y, h])} fillOpacity="0.16" />
      <polygon points={pts([x, y, h], [x + w, y, h], [x + w, y + d, h], [x, y + d, h])} fillOpacity="0.5" />
    </g>
  );
}

/** Depth-camera loop around a small office: depth bands on the walls, camera frustums along the path, points. */
function ScanScene({ id }: { id: string }) {
  const walls = pts([0, 0, 2.4], [5, 0, 2.4], [5, 0, 0], [5, 4, 0], [0, 4, 0], [0, 4, 2.4]);
  const loop = Array.from({ length: 36 }, (_, i) => {
    const a = (i / 36) * Math.PI * 2;
    return iso(2.5 + Math.cos(a) * 1.55, 2 + Math.sin(a) * 1.2, 0.05);
  });
  const cams = [0, 1.2, 2.4, 3.6, 4.8].map((a) => {
    const [cx, cy] = iso(2.5 + Math.cos(a) * 1.55, 2 + Math.sin(a) * 1.2, 1.1);
    const [tx, ty] = iso(2.5, 2, 1.0);
    const ang = Math.atan2(ty - cy, tx - cx);
    return { cx, cy, ang };
  });
  const dots = [[1.2, 0.3, 1.6], [3.9, 0.2, 2.0], [4.7, 1.4, 1.2], [4.8, 2.9, 0.6], [0.6, 3.6, 1.8], [2.1, 0.1, 0.9], [4.6, 3.6, 1.9], [0.3, 1.4, 0.5]] as const;
  return (
    <>
      <defs>
        <clipPath id={`${id}w`}><polygon points={walls} /></clipPath>
        <linearGradient id={`${id}d`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#3BA7F5" stopOpacity="0.9" />
          <stop offset="0.35" stopColor="#3DD6B5" stopOpacity="0.85" />
          <stop offset="0.7" stopColor="#FFC46B" stopOpacity="0.9" />
          <stop offset="1" stopColor="#FF6A4A" stopOpacity="0.9" />
        </linearGradient>
      </defs>
      <g clipPath={`url(#${id}w)`}>
        {Array.from({ length: 9 }, (_, i) => (
          <rect key={i} x="40" y={8 + i * 15} width="240" height="7" fill={`url(#${id}d)`} opacity={0.18 + (i % 3) * 0.06} />
        ))}
      </g>
      <g fill="#fff" stroke="#fff" strokeWidth="1.1" strokeLinejoin="round">
        <polygon points={pts([0, 0, 0], [5, 0, 0], [5, 0, 2.4], [0, 0, 2.4])} fillOpacity="0.1" />
        <polygon points={pts([0, 0, 0], [0, 4, 0], [0, 4, 2.4], [0, 0, 2.4])} fillOpacity="0.06" />
        <polygon points={pts([0, 0, 0], [5, 0, 0], [5, 4, 0], [0, 4, 0])} fillOpacity="0.14" />
        <polygon points={pts([2.8, 0, 1.0], [4.3, 0, 1.0], [4.3, 0, 1.9], [2.8, 0, 1.9])} fillOpacity="0.32" />
        <IsoBox x={1.6} y={0.2} w={1.6} d={0.8} h={0.75} />
        <IsoBox x={3.9} y={2.6} w={0.9} d={1.2} h={0.75} />
        <IsoBox x={0.2} y={2.7} w={0.6} d={1.1} h={1.3} />
      </g>
      <polyline points={loop.map((p) => p.map((v) => v.toFixed(1)).join(",")).join(" ")} fill="none" stroke="#fff"
        strokeOpacity="0.85" strokeWidth="1.6" strokeDasharray="2 5" strokeLinecap="round" />
      {cams.map(({ cx, cy, ang }, i) => (
        <g key={i} transform={`translate(${cx.toFixed(1)} ${cy.toFixed(1)}) rotate(${((ang * 180) / Math.PI).toFixed(1)})`}>
          <path d="M0 0 L14 -7 L14 7 Z" fill="#fff" fillOpacity="0.28" stroke="#fff" strokeWidth="1" strokeLinejoin="round" />
          <circle r="2.6" fill="#fff" />
        </g>
      ))}
      {dots.map(([x, y, z], i) => {
        const [sx, sy] = iso(x, y, z);
        return <circle key={i} className="art-twinkle" style={{ animationDelay: `${i * 0.35}s` }} cx={sx} cy={sy} r={1.8} fill="#fff" />;
      })}
      <defs>
        <linearGradient id={`${id}s`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#fff" stopOpacity="0" />
          <stop offset="0.5" stopColor="#fff" stopOpacity="0.45" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </linearGradient>
      </defs>
      <g clipPath={`url(#${id}w)`}>
        <rect className="art-sweep" x="-60" y="0" width="60" height="160" fill={`url(#${id}s)`} />
      </g>
    </>
  );
}

/** A small room as seen through a camera frame (used by the video and photo art). */
function RoomFrame({ x, y, w, h, tint = 0.22 }: { x: number; y: number; w: number; h: number; tint?: number }) {
  const ix = x + w * 0.22;
  const iy = y + h * 0.18;
  const iw = w * 0.56;
  const ih = h * 0.5;
  return (
    <g stroke="#fff" strokeWidth="1" strokeLinejoin="round" fill="none">
      <rect x={x} y={y} width={w} height={h} rx="5" fill="#fff" fillOpacity={tint} />
      <rect x={ix} y={iy} width={iw} height={ih} fill="#fff" fillOpacity="0.12" />
      <path d={`M${x} ${y} L${ix} ${iy} M${x + w} ${y} L${ix + iw} ${iy} M${x} ${y + h} L${ix} ${iy + ih} M${x + w} ${y + h} L${ix + iw} ${iy + ih}`} strokeOpacity="0.7" />
      <rect x={ix + iw * 0.58} y={iy + ih * 0.16} width={iw * 0.3} height={ih * 0.36} fill="#fff" fillOpacity="0.35" />
      <rect x={ix + iw * 0.1} y={iy + ih * 0.62} width={iw * 0.42} height={ih * 0.2} rx="1.5" fill="#fff" fillOpacity="0.45" />
    </g>
  );
}

/** Film strip with three frames of the walkthrough and a glass play button. */
function VideoScene() {
  const holes = Array.from({ length: 16 }, (_, i) => i * 22 - 4);
  return (
    <>
      <g className="art-film">
        <rect x="-10" y="30" width="340" height="100" fill="#1F130E" fillOpacity="0.18" />
        {holes.map((hx) => (
          <g key={hx} fill="#fff" fillOpacity="0.55">
            <rect x={hx} y="35" width="11" height="7" rx="2" />
            <rect x={hx} y="118" width="11" height="7" rx="2" />
          </g>
        ))}
        <RoomFrame x={8} y={48} w={92} h={64} />
        <RoomFrame x={114} y={48} w={92} h={64} tint={0.3} />
        <RoomFrame x={220} y={48} w={92} h={64} />
      </g>
      <g className="art-pulse" style={{ transformOrigin: "160px 80px" }}>
        <circle cx="160" cy="80" r="24" fill="#fff" fillOpacity="0.32" stroke="#fff" strokeOpacity="0.9" strokeWidth="1.5" />
        <path d="M153 69 L171 80 L153 91 Z" fill="#fff" />
      </g>
      <path d="M24 150 C 80 132, 120 156, 170 140 S 260 128, 300 146" fill="none" stroke="#fff" strokeOpacity="0.75"
        strokeWidth="1.6" strokeDasharray="2 5" strokeLinecap="round" />
    </>
  );
}

/** Three polaroids of the same room, slightly fanned out. */
function PhotosScene() {
  const cards: [number, number, number, number][] = [
    [78, 34, -12, 0],
    [160, 30, 3, 1],
    [242, 36, 14, 2],
  ];
  return (
    <>
      {cards.map(([cx, cy, rot, i]) => (
        <g key={i} className="art-float" style={{ animationDelay: `${i * 0.6}s` }}>
          <g transform={`rotate(${rot} ${cx} ${cy + 50})`}>
            <rect x={cx - 46} y={cy} width="92" height="104" rx="6" fill="#fff" fillOpacity="0.92" />
            <rect x={cx - 39} y={cy + 7} width="78" height="70" rx="3" fill="#FF8A6A" fillOpacity={0.55 - i * 0.08} />
            <g transform={`translate(${cx - 39} ${cy + 7})`}>
              <RoomFrame x={0} y={0} w={78} h={70} tint={0.12} />
            </g>
            <rect x={cx - 26} y={cy + 86} width="40" height="5" rx="2.5" fill="#76604F" fillOpacity="0.35" />
          </g>
        </g>
      ))}
    </>
  );
}

/** Where the tracked people stand in each CCTV variant (x, y of the feet). */
const CCTV_PEOPLE: [number, number][][] = [
  [[128, 118], [196, 102], [236, 132]],
  [[104, 132], [162, 104], [214, 116], [252, 140]],
  [[146, 110], [222, 128]],
];

/** Ceiling camera with its view cone, a floor grid and tracked people with boxes and ids. */
function CctvScene({ variant }: { variant: number }) {
  const floor = "M40 150 L280 150 L232 70 L88 70 Z";
  const people = CCTV_PEOPLE[variant % CCTV_PEOPLE.length].map(([x, y], i): [number, number, string, number] => [x, y, String(i + 1), i]);
  return (
    <>
      <path d={floor} fill="#fff" fillOpacity="0.1" stroke="#fff" strokeOpacity="0.5" />
      <g stroke="#fff" strokeOpacity="0.28" strokeWidth="0.8">
        {[0.2, 0.4, 0.6, 0.8].map((t) => <line key={`v${t}`} x1={40 + 240 * t} y1="150" x2={88 + 144 * t} y2="70" />)}
        {[0.25, 0.5, 0.75].map((t) => {
          const y = 150 - 80 * t;
          const x0 = 40 + 48 * t;
          return <line key={`h${t}`} x1={x0} y1={y} x2={320 - x0} y2={y} />;
        })}
      </g>
      <path d="M52 34 L300 92 L300 160 L120 160 Z" fill="#fff" fillOpacity="0.1" />
      <g transform="translate(26 18) rotate(18)">
        <rect x="-6" y="-16" width="8" height="20" rx="2" fill="#fff" fillOpacity="0.7" />
        <rect x="0" y="0" width="44" height="18" rx="5" fill="#fff" fillOpacity="0.94" />
        <rect x="-2" y="-3" width="50" height="6" rx="3" fill="#fff" fillOpacity="0.6" />
        <rect x="42" y="2" width="9" height="14" rx="3" fill="#1F130E" fillOpacity="0.55" />
        <circle cx="46.5" cy="9" r="3.2" fill="#3BA7F5" />
        <circle cx="45.6" cy="8" r="1" fill="#fff" />
        <circle cx="10" cy="9" r="2.6" className="art-rec" fill="#FF5E8A" />
      </g>
      {people.map(([x, y, label, i]) => (
        <g key={label} className="art-walk" style={{ animationDelay: `${i * -1.4}s` }}>
          <ellipse cx={x} cy={y + 2} rx="9" ry="3" fill="#FFC46B" fillOpacity="0.55" />
          <circle cx={x} cy={y - 23} r="4.5" fill="#fff" />
          <path d={`M${x - 6} ${y - 1} L${x - 5} ${y - 15} Q${x} ${y - 19} ${x + 5} ${y - 15} L${x + 6} ${y - 1} Z`} fill="#fff" fillOpacity="0.9" />
          <rect x={x - 12} y={y - 31} width="24" height="35" rx="5" fill="none" stroke="#FFB26B" strokeWidth="1.6" />
          <rect x={x - 12} y={y - 41} width="17" height="10" rx="3" fill="#FFB26B" />
          <text x={x - 3.5} y={y - 33.4} textAnchor="middle" fontSize="7.5" fontWeight="700" fill="#1F130E" fontFamily="var(--font-mono)">{label}</text>
        </g>
      ))}
    </>
  );
}

const SCENES: Record<ArtKind, (id: string, variant: number) => ReactNode> = {
  scan: (id) => <ScanScene id={id} />,
  video: () => <VideoScene />,
  photos: () => <PhotosScene />,
  cctv: (_id, variant) => <CctvScene variant={variant} />,
};

/**
 * Decorative header illustration of a sample card (fills its box; `kind` picks the scene and colours, `seed`
 * — e.g. the sample id — picks a variant so cards of the same kind differ).
 */
export function SampleArt({ kind, seed, className }: { kind: ArtKind; seed?: string; className?: string }) {
  const id = useSvgId("sa");
  const variant = variantOf(seed);
  const [from, to] = kind === "cctv" ? CCTV_BACKGROUNDS[variant % CCTV_BACKGROUNDS.length] : BACKGROUND[kind];
  return (
    <svg className={`sample-art-svg${className ? ` ${className}` : ""}`} viewBox="0 0 320 160" preserveAspectRatio="xMidYMid slice"
      aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={`${id}bg`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor={from} />
          <stop offset="1" stopColor={to} />
        </linearGradient>
        <radialGradient id={`${id}glow`} cx="0.15" cy="0.95" r="0.6">
          <stop offset="0" stopColor="#FFD3BA" stopOpacity="0.55" />
          <stop offset="1" stopColor="#FFD3BA" stopOpacity="0" />
        </radialGradient>
        <pattern id={`${id}dots`} width="12" height="12" patternUnits="userSpaceOnUse">
          <circle cx="1" cy="1" r="0.9" fill="#fff" fillOpacity="0.28" />
        </pattern>
      </defs>
      <rect width="320" height="160" fill={`url(#${id}bg)`} />
      <rect width="320" height="160" fill={`url(#${id}glow)`} />
      <rect width="320" height="160" fill={`url(#${id}dots)`} />
      {SCENES[kind](id, variant)}
    </svg>
  );
}
