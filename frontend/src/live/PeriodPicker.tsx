import { isoLocal } from "./data";

export type Period = [string, string];

/** A period ending now, as datetime-local values. */
export function lastPeriod(ms: number, end = Date.now()): Period {
  return [isoLocal(new Date(end - ms)), isoLocal(new Date(end))];
}

const PRESETS: { label: string; ms: number }[] = [
  { label: "Last hour", ms: 3600_000 },
  { label: "8 hours", ms: 8 * 3600_000 },
  { label: "24 hours", ms: 24 * 3600_000 },
  { label: "7 days", ms: 7 * 86400_000 },
];

/** From / To fields plus quick ranges ("Last hour", "8 hours"…). */
export function PeriodPicker({ value, onChange, label, presets = true, onPreset }: {
  value: Period; onChange: (p: Period) => void; label?: string; presets?: boolean;
  /** Called after a quick range is picked (e.g. to load it right away). */
  onPreset?: (p: Period) => void;
}) {
  return (
    <div className="period">
      {label && <span className="period-label">{label}</span>}
      <div className="period-fields">
        <label className="field"><span>From</span>
          <input type="datetime-local" value={value[0]} max={value[1]} onChange={(e) => onChange([e.target.value, value[1]])} />
        </label>
        <label className="field"><span>To</span>
          <input type="datetime-local" value={value[1]} min={value[0]} onChange={(e) => onChange([value[0], e.target.value])} />
        </label>
      </div>
      {presets && (
        <div className="period-presets" role="group" aria-label="Quick ranges">
          {PRESETS.map((p) => (
            <button key={p.label} type="button" className="chip period-chip" onClick={() => {
              const next = lastPeriod(p.ms);
              onChange(next);
              onPreset?.(next);
            }}>{p.label}</button>
          ))}
        </div>
      )}
    </div>
  );
}

/** ISO strings (UTC) of a period, for the API. */
export const periodQuery = (p: Period) => ({ start: new Date(p[0]).toISOString(), end: new Date(p[1]).toISOString() });

export const validPeriod = (p: Period) => {
  const a = new Date(p[0]).getTime(), b = new Date(p[1]).getTime();
  return Number.isFinite(a) && Number.isFinite(b) && b > a;
};
