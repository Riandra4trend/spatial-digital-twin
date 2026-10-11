import { useLayoutEffect, useRef, useState } from "react";

import type { KpiRange } from "../api/types";
import { fmtNum } from "../lib/format";

/** Width of an element in CSS px, kept up to date (charts draw at 1:1 so their text stays readable). */
function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.round(entry.contentRect.width);
      if (w > 0) setWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Median line with a p10–p90 band over time (simulation results are shown as ranges, DT-FR-64). */
export function BandChart({ title, unit, x, labels, median, p10, p90, height = 170 }: {
  title: string; unit: string; x: number[]; labels?: string[]; median: number[]; p10?: number[]; p90?: number[]; height?: number;
}) {
  const [ref, measured] = useWidth<HTMLElement>(560);
  if (!x.length) return null;
  const W = Math.max(240, measured), H = height, L = 44, B = 24, T = 10, R = 10;
  const ymax = Math.max(1e-6, ...median, ...(p90 || []));
  const sx = (i: number) => L + ((x[i] - x[0]) / Math.max(x[x.length - 1] - x[0], 1)) * (W - L - R);
  const sy = (v: number) => T + (1 - v / ymax) * (H - T - B);
  const line = median.map((v, i) => `${i ? "L" : "M"}${sx(i).toFixed(1)} ${sy(v).toFixed(1)}`).join("");
  const band = p10 && p90 ? [...p90.map((v, i) => `${i ? "L" : "M"}${sx(i).toFixed(1)} ${sy(v).toFixed(1)}`),
    ...p10.map((_, j) => { const i = p10.length - 1 - j; return `L${sx(i).toFixed(1)} ${sy(p10[i]).toFixed(1)}`; })].join("") + "Z" : "";
  const ticks = [0, 0.5, 1].map((f) => f * ymax);
  const step = Math.max(1, Math.ceil(x.length / Math.max(2, Math.floor((W - L - R) / 70))));
  return (
    <figure ref={ref} style={{ margin: 0, minWidth: 0 }}>
      <figcaption className="small" style={{ fontWeight: 650 }}>{title} <span className="muted" style={{ fontWeight: 500 }}>({unit}; line = median, band = p10–p90)</span></figcaption>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} style={{ display: "block", maxWidth: "100%", height: "auto", overflow: "visible" }} role="img" aria-label={title}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={sy(t)} y2={sy(t)} stroke="var(--border)" strokeDasharray={t ? "3 4" : undefined} />
            <text x={L - 6} y={sy(t) + 4} fontSize={11} textAnchor="end" fill="var(--text-2)" fontFamily="var(--font-mono)">{fmtNum(t, t < 10 ? 1 : 0)}</text>
          </g>
        ))}
        {band && <path d={band} fill="var(--holo)" fillOpacity={0.16} />}
        <path d={line} fill="none" stroke="var(--holo)" strokeWidth={2.2} strokeLinejoin="round" strokeLinecap="round" />
        {x.map((_, i) => i % step === 0 && (
          <text key={i} x={sx(i)} y={H - 6} fontSize={11} textAnchor="middle" fill="var(--text-2)" fontFamily="var(--font-mono)">{labels?.[i] ?? x[i]}</text>
        ))}
      </svg>
    </figure>
  );
}

export function KpiCard({ k, delta }: { k: KpiRange; delta?: { pct: number | null; better: boolean | null; significant: boolean } }) {
  const unit = k.unit && k.unit !== "%" ? ` ${k.unit}` : k.unit || "";
  return (
    <div className="kpi" title={k.description}>
      <span className="small muted">{k.label}</span>
      <span className="v">{fmtNum(k.median, k.median !== null && Math.abs(k.median) >= 100 ? 0 : 1)}{unit}</span>
      <span className="r">range {fmtNum(k.p10)}–{fmtNum(k.p90)}{unit}</span>
      {delta && delta.pct !== null && (
        <span className={`badge ${delta.better === null ? "" : delta.better ? "ok" : "err"}`}>
          {delta.pct > 0 ? "+" : ""}{delta.pct.toFixed(0)}% vs baseline{delta.significant ? "" : " (within noise)"}
        </span>
      )}
    </div>
  );
}
