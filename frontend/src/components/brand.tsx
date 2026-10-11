import { useId } from "react";

/** SVG-safe unique id prefix (React ids contain characters that url(#…) references dislike). */
function useSvgId(prefix: string) {
  return `${prefix}${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

/** The "twin" mark: a holo square and a sunset square overlapping in a glassy intersection. */
export function LogoMark({ size = 30, title }: { size?: number; title?: string }) {
  const id = useSvgId("lm");
  return (
    <svg className="logo-mark" width={size} height={size} viewBox="0 0 32 32" role={title ? "img" : undefined} aria-hidden={title ? undefined : true}>
      {title && <title>{title}</title>}
      <defs>
        <linearGradient id={`${id}s`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#FF9A4D" />
          <stop offset="0.45" stopColor="#FF6A4A" />
          <stop offset="1" stopColor="#FF5E8A" />
        </linearGradient>
        <linearGradient id={`${id}h`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#6E54F5" />
          <stop offset="1" stopColor="#3BA7F5" />
        </linearGradient>
      </defs>
      <rect x="12" y="3" width="17" height="17" rx="5" fill={`url(#${id}h)`} />
      <rect x="3" y="12" width="17" height="17" rx="5" fill={`url(#${id}s)`} />
      <path d="M12 12H15A5 5 0 0 1 20 17V20H17A5 5 0 0 1 12 15Z" fill="#fff" fillOpacity="0.6" />
    </svg>
  );
}

/** Logo mark plus the "Spatial Twin" wordmark (`compact` shows the mark only). */
export function Logo({ compact, size = 30 }: { compact?: boolean; size?: number }) {
  return (
    <span className={`logo${compact ? " compact" : ""}`}>
      <LogoMark size={size} title={compact ? "Spatial Twin" : undefined} />
      {!compact && <span className="logo-word">Spatial <b>Twin</b></span>}
    </span>
  );
}

/** Isometric projection used by TwinScene (x right-down, y left-down, z up; 1 unit ≈ 30 px). */
function iso(x: number, y: number, z = 0): string {
  return `${(230 + (x - y) * 25.98).toFixed(1)},${(95 + (x + y) * 15 - z * 30).toFixed(1)}`;
}

const pts = (...p: [number, number, number?][]) => p.map(([x, y, z]) => iso(x, y, z)).join(" ");

function IsoBox({ x, y, w, d, h }: { x: number; y: number; w: number; d: number; h: number }) {
  return (
    <g>
      <polygon points={pts([x, y + d, 0], [x + w, y + d, 0], [x + w, y + d, h], [x, y + d, h])} fillOpacity="0.26" />
      <polygon points={pts([x + w, y, 0], [x + w, y + d, 0], [x + w, y + d, h], [x + w, y, h])} fillOpacity="0.16" />
      <polygon points={pts([x, y, h], [x + w, y, h], [x + w, y + d, h], [x, y + d, h])} fillOpacity="0.5" />
    </g>
  );
}

/**
 * Line-art isometric room with furniture, tracked people and a sweeping scan beam, drawn in `currentColor`
 * (white on the login hero). Decorative.
 */
export function TwinScene({ className }: { className?: string }) {
  const id = useSvgId("twin");
  const room = pts([0, 0, 2.6], [6, 0, 2.6], [6, 0, 0], [6, 5, 0], [0, 5, 0], [0, 5, 2.6]);
  return (
    <svg className={`twin-art${className ? ` ${className}` : ""}`} viewBox="84 4 326 270" aria-hidden="true" focusable="false">
      <defs>
        <clipPath id={`${id}c`}><polygon points={room} /></clipPath>
        <linearGradient id={`${id}b`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#fff" stopOpacity="0" />
          <stop offset="0.5" stopColor="#fff" stopOpacity="0.55" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </linearGradient>
        <filter id={`${id}g`} x="-1" y="-1" width="3" height="3"><feGaussianBlur stdDeviation="3" /></filter>
      </defs>
      <g fill="currentColor" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round">
        <polygon points={pts([0, 0, 0], [6, 0, 0], [6, 0, 2.6], [0, 0, 2.6])} fillOpacity="0.12" />
        <polygon points={pts([0, 0, 0], [0, 5, 0], [0, 5, 2.6], [0, 0, 2.6])} fillOpacity="0.07" />
        <polygon points={pts([0, 0, 0], [6, 0, 0], [6, 5, 0], [0, 5, 0])} fillOpacity="0.16" />
        <polygon points={pts([3.4, 0, 1.05], [5.2, 0, 1.05], [5.2, 0, 2.05], [3.4, 0, 2.05])} fillOpacity="0.3" />
        <polygon points={pts([0, 1.3, 0], [0, 2.3, 0], [0, 2.3, 2.05], [0, 1.3, 2.05])} fillOpacity="0.22" />
        <g strokeOpacity="0.28" fill="none" strokeWidth="0.8">
          {[1, 2, 3, 4, 5].map((i) => <polyline key={`x${i}`} points={pts([i, 0, 0], [i, 5, 0])} />)}
          {[1, 2, 3, 4].map((i) => <polyline key={`y${i}`} points={pts([0, i, 0], [6, i, 0])} />)}
        </g>
        <IsoBox x={2.4} y={1.9} w={1.5} d={1} h={0.75} />
        <IsoBox x={2.65} y={3.25} w={0.5} d={0.5} h={0.45} />
        <IsoBox x={3.4} y={3.25} w={0.5} d={0.5} h={0.45} />
        <IsoBox x={2.65} y={1.1} w={0.5} d={0.5} h={0.45} />
        <IsoBox x={4.6} y={3.6} w={1.1} d={1.1} h={0.9} />
        <IsoBox x={0.2} y={3.2} w={0.7} d={1.6} h={1.05} />
      </g>
      <g clipPath={`url(#${id}c)`}>
        <rect className="twin-beam" x="-90" y="0" width="90" height="290" fill={`url(#${id}b)`} />
      </g>
      <g fill="none" strokeWidth="1.6" strokeLinecap="round" strokeDasharray="1 5">
        <polyline points={pts([1.1, 1.8], [1.4, 2.9], [2, 4.3])} stroke="#3A2BB8" strokeOpacity="0.55" />
        <polyline points={pts([5.4, 1.2], [4.8, 2.1], [4.4, 2.8])} stroke="#0B6E5C" strokeOpacity="0.55" />
      </g>
      {([[2, 4.3, "#4B37E0"], [4.4, 2.8, "#0E9A80"], [1.5, 0.8, "#4B37E0"]] as const).map(([x, y, c], i) => {
        const [sx, sy] = iso(x, y).split(",").map(Number);
        return (
          <g key={i} className={`twin-person p${i}`}>
            <circle cx={sx} cy={sy} r="9" fill={c} opacity="0.45" filter={`url(#${id}g)`} />
            <circle cx={sx} cy={sy} r="5" fill={c} stroke="#fff" strokeWidth="1.6" />
          </g>
        );
      })}
      <g fill="currentColor" fontFamily="var(--font-mono)" fontSize="11" fontWeight="600">
        <polyline points={pts([6.25, 0, 0], [6.25, 5, 0])} fill="none" stroke="currentColor" strokeOpacity="0.7" strokeDasharray="3 3" />
        <text x="350" y="252" opacity="0.85">5.00 m</text>
        <polyline points={pts([0, 5.25, 0], [6, 5.25, 0])} fill="none" stroke="currentColor" strokeOpacity="0.7" strokeDasharray="3 3" />
        <text x="140" y="250" opacity="0.85">6.00 m</text>
      </g>
    </svg>
  );
}

export type OrbiMood = "idle" | "thinking" | "happy" | "sad" | "wave" | "curious";

const EYE = "#2B1D16";

function Face({ mood }: { mood: OrbiMood }) {
  const stroke = { stroke: EYE, strokeWidth: 3.4, strokeLinecap: "round" as const, fill: "none" };
  if (mood === "happy" || mood === "wave") {
    return (
      <g>
        <g className="orbi-eyes">
          <path d="M43 61 q6 -8 12 0" {...stroke} />
          <path d="M65 61 q6 -8 12 0" {...stroke} />
        </g>
        <ellipse cx="40" cy="71" rx="5.5" ry="3.2" fill="#FF3D7A" opacity="0.32" />
        <ellipse cx="80" cy="71" rx="5.5" ry="3.2" fill="#FF3D7A" opacity="0.32" />
        <path d="M51 70 q9 11 18 0 z" fill="#5A1E2A" />
        <path d="M55 74.5 q5 3.2 10 0" fill="#FF7A8C" />
      </g>
    );
  }
  if (mood === "sad") {
    return (
      <g>
        <path d="M41 54 l9 -3.5" {...stroke} strokeWidth={2.6} />
        <path d="M79 54 l-9 -3.5" {...stroke} strokeWidth={2.6} />
        <g className="orbi-eyes">
          <ellipse cx="48" cy="62" rx="4" ry="4.8" fill={EYE} />
          <ellipse cx="72" cy="62" rx="4" ry="4.8" fill={EYE} />
          <circle cx="49.3" cy="60.2" r="1.3" fill="#fff" />
          <circle cx="73.3" cy="60.2" r="1.3" fill="#fff" />
        </g>
        <path d="M52 77 q8 -6.5 16 0" {...stroke} strokeWidth={3} />
      </g>
    );
  }
  return (
    <g>
      {mood === "curious" && <path d="M64 50 q7 -5.5 14 -1.5" {...stroke} strokeWidth={2.6} />}
      <g className="orbi-eyes">
        <ellipse cx="49" cy="60" rx="4.6" ry="6.2" fill={EYE} />
        <ellipse cx="71" cy="60" rx="4.6" ry={mood === "curious" ? 6.8 : 6.2} fill={EYE} />
        <circle cx="50.7" cy="57.4" r="1.6" fill="#fff" />
        <circle cx="72.7" cy="57.4" r="1.6" fill="#fff" />
      </g>
      {mood === "thinking" ? (
        <ellipse cx="63" cy="74" rx="3.4" ry="2.8" fill="#5A1E2A" />
      ) : mood === "curious" ? (
        <path d="M53 74 q7 2.5 14 -1.5" {...stroke} strokeWidth={3} />
      ) : (
        <path d="M53 72 q7 6 14 0" {...stroke} strokeWidth={3} />
      )}
    </g>
  );
}

/**
 * Orbi, the mascot: a sunset orb with an orbiting holo ring and blinking eyes. Moods animate with CSS
 * (thinking: the ring speeds up and the eyes glance; happy / wave: ^^ eyes and a bounce; sad: droopy;
 * curious: a raised eyebrow, e.g. for a "partial" verdict). Static under reduced motion. Decorative (aria-hidden).
 */
export function Orbi({ mood = "idle", size = 96, className }: { mood?: OrbiMood; size?: number; className?: string }) {
  const id = useSvgId("orbi");
  const tilt = mood === "sad" ? "rotate(6 60 62)" : "rotate(-14 60 62)";
  return (
    <svg className={`orbi orbi-${mood}${className ? ` ${className}` : ""}`} width={size} height={size} viewBox="0 0 120 120" aria-hidden="true" focusable="false">
      <defs>
        <radialGradient id={`${id}b`} cx="0.36" cy="0.3" r="0.78">
          <stop offset="0" stopColor="#FFD9B0" />
          <stop offset="0.42" stopColor="#FF8A4C" />
          <stop offset="1" stopColor="#FF4F86" />
        </radialGradient>
        <linearGradient id={`${id}r`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#6E54F5" />
          <stop offset="1" stopColor="#3BA7F5" />
        </linearGradient>
      </defs>
      <ellipse className="orbi-shadow" cx="60" cy="110" rx="25" ry="4.5" />
      <g className="orbi-float">
        <g transform={tilt}>
          <path d="M8 62A52 15 0 0 1 112 62" fill="none" stroke={`url(#${id}r)`} strokeWidth="4" strokeLinecap="round" opacity="0.55" />
        </g>
        <circle cx="60" cy="62" r="34" fill={`url(#${id}b)`} />
        <ellipse cx="47" cy="45" rx="11" ry="6.5" fill="#fff" opacity="0.42" transform="rotate(-28 47 45)" />
        <Face mood={mood} />
        <g transform={tilt}>
          <path d="M112 62A52 15 0 0 1 8 62" fill="none" stroke={`url(#${id}r)`} strokeWidth="4" strokeLinecap="round" />
          <path className="orbi-ring-spin" d="M112 62A52 15 0 0 1 8 62" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" opacity="0.85" />
        </g>
        {mood === "wave" && (
          <g className="orbi-arm">
            <path d="M90 72 Q100 66 104 52" fill="none" stroke="#FF6A55" strokeWidth="6" strokeLinecap="round" />
            <circle cx="104.5" cy="49" r="6.5" fill={`url(#${id}b)`} />
          </g>
        )}
      </g>
    </svg>
  );
}
