import { useMemo } from "react";

import type { TrajectoryData } from "../api/lab";
import type { Vec2 } from "../api/types";
import { trajectoryShape } from "./geometry";

/** Colour along the path: sunset at the start, holo at the end (themed through CSS variables). */
export const pathColor = (t: number) => `color-mix(in oklab, var(--accent) ${Math.round((1 - t) * 100)}%, var(--holo))`;

/**
 * Top-down camera path (SVG at true pixel size): the route coloured from start (sunset) to end (holo), an arrow
 * where the camera looked every few positions, start and end markers, a metre grid with a scale bar, and the room
 * outline behind it when the plan is known.
 */
export function TrajectoryPlot({ data, width, height, outline }: {
  data: TrajectoryData; width: number; height: number; outline?: Vec2[] | null;
}) {
  const s = useMemo(() => trajectoryShape(data, width, height, { outline }), [data, width, height, outline]);
  const label = `Top view of the camera path: ${s.count} camera position${s.count === 1 ? "" : "s"}${s.metric ? `, ${s.pathLength.toFixed(1)} m walked` : ""}`;
  // labels go left of their marker near the right edge, and apart when the path ends where it started
  const startLeft = !!s.start && s.start.x > width - 60;
  const close = !!s.start && !!s.end && Math.hypot(s.start.x - s.end.x, s.start.y - s.end.y) < 30;
  const endLeft = !!s.end && (s.end.x > width - 52 || (close && !startLeft));
  return (
    <svg className="lab-svg lab-traj" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label}>
      <g className="lab-grid" aria-hidden="true">
        {s.grid.x.map((x) => <line key={`x${x}`} x1={x} x2={x} y1={0} y2={height} />)}
        {s.grid.y.map((y) => <line key={`y${y}`} x1={0} x2={width} y1={y} y2={y} />)}
      </g>
      {s.outline && <path className="lab-traj-room" d={s.outline} />}
      <g strokeLinecap="round">
        {s.segments.map((g, i) => (
          <line key={i} x1={g.x1} y1={g.y1} x2={g.x2} y2={g.y2} strokeWidth={2.6} style={{ stroke: pathColor(g.t) }} />
        ))}
      </g>
      <g aria-hidden="true">
        {s.arrows.map((a, i) => <polygon key={i} points={a.points} style={{ fill: pathColor(a.t) }} opacity={0.85} />)}
        {s.dots.map((d, i) => <circle key={i} cx={d.x} cy={d.y} r={2.3} style={{ fill: pathColor(d.t) }} />)}
      </g>
      {s.end && (
        <g className="lab-traj-end" transform={`translate(${s.end.x} ${s.end.y})`}>
          <rect x={-6} y={-6} width={12} height={12} rx={3} transform="rotate(45)" />
          <text x={endLeft ? -11 : 11} y={close ? -10 : 4} textAnchor={endLeft ? "end" : "start"}>End</text>
        </g>
      )}
      {s.start && (
        <g className="lab-traj-start" transform={`translate(${s.start.x} ${s.start.y})`}>
          <circle r={7} />
          <text x={startLeft ? -11 : 11} y={close ? 14 : 4} textAnchor={startLeft ? "end" : "start"}>Start</text>
        </g>
      )}
      {s.scaleBar && (
        <g className="lab-scalebar" transform={`translate(${s.scaleBar.x} ${s.scaleBar.y})`}>
          <path d={`M0,-4V0H${s.scaleBar.length}V-4`} />
          <text x={s.scaleBar.length + 6} y={1}>{s.scaleBar.label}</text>
        </g>
      )}
    </svg>
  );
}
