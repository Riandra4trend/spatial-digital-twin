import { useState, type KeyboardEvent, type PointerEvent } from "react";

import { indexAt, niceScale, peakIndex, timeTicks } from "./chartMath";
import { fmtKpi, unitText, type SeriesBand } from "./kpis";
import { useWidth } from "./useWidth";

const TONES = { holo: "var(--holo)", sunset: "var(--accent)", mint: "var(--ok)" } as const;
export type ChartTone = keyof typeof TONES;

const fmtTick = (v: number, digits: number) => (v === 0 ? "0" : v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }));

/**
 * A per-minute simulation series: the median of the runs as a line and the likely range (p10–p90) as a band,
 * with nice y ticks, clock-aligned x ticks (11 px), the peak marked, and a crosshair read-out on hover, touch
 * or arrow keys.
 */
export function SeriesChart({ band, height = 190, tone = "holo" }: { band: SeriesBand; height?: number; tone?: ChartTone }) {
  // The chart draws at 1:1 (its 11 px labels stay 11 px), so it needs its real width.
  const [ref, measured] = useWidth<HTMLDivElement>(480);
  const W = Math.max(200, measured);
  const [hover, setHover] = useState<number | null>(null);
  const n = band.median.length;
  if (!n) return null;
  const color = TONES[tone];
  const H = height;
  const hasBand = band.p10?.length === n && band.p90?.length === n;
  const hi = Math.max(0, ...band.median.filter(Number.isFinite), ...(hasBand ? band.p90.filter(Number.isFinite) : []));
  const scale = niceScale(hi, H >= 170 ? 4 : 3);
  const tickText = scale.ticks.map((t) => fmtTick(t, scale.digits));
  const L = 12 + Math.max(...tickText.map((s) => s.length)) * 6.8;
  const R = 16;
  const T = 16;
  const B = 28;
  const x = (i: number) => L + (n <= 1 ? 0 : (i / (n - 1)) * (W - L - R));
  const y = (v: number) => T + (1 - Math.min(Math.max(v, 0), scale.max) / scale.max) * (H - T - B);
  const pt = (i: number, v: number) => `${x(i).toFixed(1)} ${y(v).toFixed(1)}`;
  const line = band.median.map((v, i) => `${i ? "L" : "M"}${pt(i, v)}`).join("");
  const area = hasBand
    ? `${band.p90.map((v, i) => `${i ? "L" : "M"}${pt(i, v)}`).join("")}${band.p10.map((_, j) => `L${pt(n - 1 - j, band.p10[n - 1 - j])}`).join("")}Z`
    : "";
  const xticks = timeTicks(band.clock, W - L - R);
  const pi = peakIndex(band.median);
  const peak = pi >= 0 ? band.median[pi] : null;
  const cur = hover !== null && hover >= 0 && hover < n ? hover : null;
  const label = band.clock[cur ?? 0] ?? "";
  const unit = band.unit;
  const summary = peak !== null ? `${band.label}: peaks at ${fmtKpi(peak, unit)}${unitText(unit)} around ${band.clock[pi] ?? ""}` : band.label;

  const onMove = (e: PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    setHover(indexAt(e.clientX - r.left, L, W - R, n));
  };
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && e.key !== "Home" && e.key !== "End") return;
    e.preventDefault();
    const step = e.shiftKey ? 15 : 1;
    setHover((h) => {
      const base = h ?? Math.max(0, pi);
      if (e.key === "Home") return 0;
      if (e.key === "End") return n - 1;
      return Math.min(n - 1, Math.max(0, base + (e.key === "ArrowRight" ? step : -step)));
    });
  };

  const tipLeft = cur !== null ? Math.min(Math.max(x(cur) - 80, 4), W - 164) : 0;
  const peakX = pi >= 0 ? x(pi) : 0;
  const peakAnchor = peakX > W - R - 30 ? "end" : peakX < L + 30 ? "start" : "middle";

  return (
    <div ref={ref} className="series-chart" tabIndex={0} role="group" aria-label={`${summary}. Use the arrow keys to read values.`}
      onKeyDown={onKey} onBlur={() => setHover(null)}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={summary}
        onPointerMove={onMove} onPointerDown={onMove} onPointerLeave={(e) => e.pointerType === "mouse" && setHover(null)}>
        {scale.ticks.map((t, i) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} className={i ? "grid" : "axis"} />
            <text x={L - 8} y={y(t) + 4} textAnchor="end" className="tick">{tickText[i]}</text>
          </g>
        ))}
        {xticks.map(({ index, label: l }) => (
          <g key={index}>
            <line x1={x(index)} x2={x(index)} y1={H - B} y2={H - B + 4} className="axis" />
            <text x={x(index)} y={H - 8} textAnchor={index === 0 && x(index) - L < 18 ? "start" : "middle"} className="tick">{l}</text>
          </g>
        ))}
        {area && <path d={area} fill={color} fillOpacity={0.15} />}
        <path d={line} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {peak !== null && peak > 0 && cur === null && (
          <g className="peak">
            <circle cx={peakX} cy={y(peak)} r={4.5} fill="var(--surface-solid)" stroke={color} strokeWidth={2.2} />
            <text x={peakX} y={Math.max(11, y(peak) - 9)} textAnchor={peakAnchor} className="peak-label">peak {fmtKpi(peak, unit)}</text>
          </g>
        )}
        {cur !== null && (
          <g className="cursor">
            <line x1={x(cur)} x2={x(cur)} y1={T - 6} y2={H - B} />
            {hasBand && <line x1={x(cur) - 5} x2={x(cur) + 5} y1={y(band.p90[cur])} y2={y(band.p90[cur])} className="whisker" />}
            {hasBand && <line x1={x(cur) - 5} x2={x(cur) + 5} y1={y(band.p10[cur])} y2={y(band.p10[cur])} className="whisker" />}
            <circle cx={x(cur)} cy={y(band.median[cur])} r={4.5} fill={color} stroke="var(--surface-solid)" strokeWidth={2} />
          </g>
        )}
      </svg>
      {cur !== null && (
        <div className="chart-tip" style={{ left: tipLeft }} aria-live="polite">
          <b className="mono">{label}</b>
          <span><span className="mono">{fmtKpi(band.median[cur], unit)}</span>{unitText(unit)}</span>
          {hasBand && <span className="muted mono">likely {fmtKpi(band.p10[cur], unit)}–{fmtKpi(band.p90[cur], unit)}</span>}
        </div>
      )}
    </div>
  );
}
