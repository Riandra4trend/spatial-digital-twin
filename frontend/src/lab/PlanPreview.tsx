import { useMemo } from "react";

import type { LabObject, PlanData } from "../api/lab";
import { planShape } from "./geometry";

/**
 * The traced floor plan (SVG at true pixel size, themed through --wall and --viz-* tokens): floor outline, walls,
 * doors / windows / open passages, columns, the camera path and, for the furniture stage, the detected objects.
 * Outline width and depth are labelled in metres.
 */
export function PlanPreview({ plan, width, height, objects, showCameras = true }: {
  plan: PlanData; width: number; height: number; objects?: LabObject[] | null; showCameras?: boolean;
}) {
  const s = useMemo(() => planShape(plan, width, height, { objects }), [plan, width, height, objects]);
  const { walls, doors, windows } = s.counts;
  const what = [`${walls} wall${walls === 1 ? "" : "s"}`, `${doors} door${doors === 1 ? "" : "s"}`, `${windows} window${windows === 1 ? "" : "s"}`];
  if (objects?.length) what.push(`${objects.length} object${objects.length === 1 ? "" : "s"}`);
  return (
    <svg className="lab-svg lab-plan" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img"
      aria-label={`Floor plan: ${what.join(", ")}`}>
      <g className="lab-grid" aria-hidden="true">
        {s.grid.x.map((x) => <line key={`x${x}`} x1={x} x2={x} y1={0} y2={height} />)}
        {s.grid.y.map((y) => <line key={`y${y}`} x1={0} x2={width} y1={y} y2={y} />)}
      </g>
      {s.outline && <path className="lab-plan-floor" d={s.outline} />}
      {showCameras && s.cameras && <polyline className="lab-plan-cams" points={s.cameras} />}
      {showCameras && s.cameraStart && <circle className="lab-plan-cam-start" cx={s.cameraStart.x} cy={s.cameraStart.y} r={4} />}
      {s.objects.map((o) => (
        <g key={o.key} className="lab-plan-obj">
          <polygon points={o.points} />
          {o.w >= 34 && o.h >= 14 && <text x={o.cx} y={o.cy + 4} textAnchor="middle">{o.label}</text>}
        </g>
      ))}
      <g className="lab-plan-walls">
        {s.walls.map((w, i) => <line key={i} x1={w.x1} y1={w.y1} x2={w.x2} y2={w.y2} strokeWidth={w.w} />)}
      </g>
      {s.columns.map((c, i) => <rect key={i} className="lab-plan-col" x={c.x - c.s / 2} y={c.y - c.s / 2} width={c.s} height={c.s} rx={1.5} />)}
      {s.openings.map((o, i) => (
        <g key={i} className={`lab-plan-open ${o.kind}`}>
          <line className="cut" x1={o.x1} y1={o.y1} x2={o.x2} y2={o.y2} strokeWidth={o.w} />
          <line className="mark" x1={o.x1} y1={o.y1} x2={o.x2} y2={o.y2} strokeWidth={Math.max(3, o.w * 0.5)} />
        </g>
      ))}
      {s.dims.w && <text className="lab-dim" x={s.dims.w.x} y={s.dims.w.y} textAnchor="middle">{`${s.dims.w.value.toFixed(2)} m`}</text>}
      {s.dims.d && (
        <text className="lab-dim" x={s.dims.d.x} y={s.dims.d.y} textAnchor="middle" transform={`rotate(-90 ${s.dims.d.x} ${s.dims.d.y})`}>
          {`${s.dims.d.value.toFixed(2)} m`}
        </text>
      )}
    </svg>
  );
}
