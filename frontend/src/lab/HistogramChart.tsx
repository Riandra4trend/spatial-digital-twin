import { useId, useMemo } from "react";

import type { HistogramChartData } from "../api/lab";
import { histogramShape } from "./geometry";

const MARK_CLASS: Record<string, string> = { floor: "floor", ceiling: "ceiling", camera: "camera" };

/**
 * Where the horizontal surfaces are: height above the floor runs up (floor at the bottom, ceiling at the top, like
 * a cut through the room), the number of points runs right on a square-root scale. Floor, ceiling and the camera
 * height are marked. SVG at true pixel size.
 */
export function HistogramChart({ chart, width, height, cameraHeight }: {
  chart: HistogramChartData; width: number; height: number; cameraHeight?: number | null;
}) {
  const s = useMemo(() => histogramShape(chart, width, height, { cameraHeight }), [chart, width, height, cameraHeight]);
  const gid = `hg${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const marks = s.marks.map((m) => `${m.label} ${m.value.toFixed(2)} m`).join(", ");
  // two-line labels need ~26 px: push a label down when it would sit on the one above
  const labelY = new Map<string, number>();
  let last = -Infinity;
  for (const m of [...s.marks].sort((a, b) => a.y - b.y)) {
    const y = Math.max(m.y, last + 26);
    labelY.set(m.key, Math.min(y, height - 14));
    last = y;
  }
  return (
    <svg className="lab-svg lab-hist" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img"
      aria-label={`Height histogram of horizontal surfaces${marks ? `: ${marks}` : ""}`}>
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" style={{ stopColor: "var(--accent)", stopOpacity: 0.55 }} />
          <stop offset="1" style={{ stopColor: "var(--accent-2)", stopOpacity: 0.35 }} />
        </linearGradient>
      </defs>
      <g className="lab-grid" aria-hidden="true">
        {s.ticks.map((t) => <line key={t.label} x1={s.plot.left} x2={s.plot.right} y1={t.y} y2={t.y} />)}
      </g>
      <g className="lab-axis" aria-hidden="true">
        {s.ticks.map((t) => <text key={t.label} x={s.plot.left - 8} y={t.y + 4} textAnchor="end">{t.label}</text>)}
        <line x1={s.plot.left} x2={s.plot.left} y1={s.plot.top} y2={s.plot.bottom} />
        <text x={s.plot.left} y={height - 6}>{width < 380 ? "points (√ scale) →" : "points at each height (square-root scale) →"}</text>
      </g>
      {s.area && <path d={s.area} fill={`url(#${gid})`} />}
      {s.line && <path className="lab-hist-line" d={s.line} />}
      {s.marks.map((m) => (
        <g key={m.key} className={`lab-mark ${MARK_CLASS[m.key] ?? ""}`}>
          <line x1={s.plot.left} x2={s.plot.right + 4} y1={m.y} y2={m.y} />
          <circle cx={s.plot.left} cy={m.y} r={3.5} />
          <text className="lab-mark-name" x={s.plot.right + 8} y={(labelY.get(m.key) ?? m.y) - 2}>{m.label}</text>
          <text className="lab-mark-value" x={s.plot.right + 8} y={(labelY.get(m.key) ?? m.y) + 11}>{`${m.value.toFixed(2)} m`}</text>
        </g>
      ))}
    </svg>
  );
}
