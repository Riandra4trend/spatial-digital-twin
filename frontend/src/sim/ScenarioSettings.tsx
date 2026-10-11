import { CalendarClock, Plus, RotateCcw, Save, SlidersHorizontal, UserRound, Users, X } from "lucide-react";
import { useState, type Dispatch, type SetStateAction } from "react";

import { api } from "../api/client";
import type { Option, Scenario, SimTemplate } from "../api/types";
import { Field, IconButton, NumberInput, Section, Segmented } from "../components/ui";
import { toast } from "../store/toast";
import { clockAdd } from "./kpis";
import {
  DIST_KIND_LABEL, DIST_PARAMS, PARAM_LABEL, PARAMS, SHAPES, describeDist, optionLabel, serviceLabel, switchDistKind, words, type Dist, type DistKind,
} from "./scenario";

export interface RateSegment { start_min: number; end_min: number; rate_per_h: number }
export interface Demand {
  mode: "rate_table" | "window" | "history";
  segments?: RateSegment[];
  total?: number | null;
  window_start_min?: number | null;
  window_end_min?: number | null;
  shape?: string;
  start_time?: string;
  arrivals_min?: number[];
  [key: string]: unknown;
}
export interface ScenarioCfg {
  duration_min: number;
  warmup_min: number;
  seeds: number;
  demand: Demand;
  staffing: { counts: Record<string, number>; shifts?: { role: string }[] };
  service: Record<string, Dist>;
  params: Record<string, unknown>;
  [key: string]: unknown;
}

type SetCfg = Dispatch<SetStateAction<ScenarioCfg>>;

function DistEditor({ value, onChange }: { value: Dist; onChange: (d: Dist) => void }) {
  const unit = value.unit === "count" ? undefined : value.unit;
  return (
    <div className="dist-editor">
      <select aria-label="Shape" value={value.kind} onChange={(e) => onChange(switchDistKind(value, e.target.value as DistKind))}>
        {(Object.keys(DIST_KIND_LABEL) as DistKind[]).map((k) => <option key={k} value={k}>{DIST_KIND_LABEL[k]}</option>)}
      </select>
      <div className="dist-params">
        {DIST_PARAMS[value.kind].map((p) => (
          <label key={p} className="dist-param">
            <span>{PARAM_LABEL[p]}</span>
            <NumberInput value={Number(value[p] ?? 0)} min={0} suffix={unit}
              onCommit={(v) => onChange({ ...value, [p]: v })} />
          </label>
        ))}
      </div>
    </div>
  );
}

function HistoryDemand({ spaceId, count, onLoaded }: { spaceId: string; count: number; onLoaded: (d: Demand) => void }) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [busy, setBusy] = useState(false);
  const load = async () => {
    setBusy(true);
    try {
      const r = await api.get<{ demand: Demand; arrivals: number }>(`/spaces/${spaceId}/demand`, {
        start: new Date(start).toISOString(), end: new Date(end).toISOString(),
      });
      onLoaded(r.demand);
      toast.success(`${r.arrivals.toLocaleString()} recorded arrivals loaded.`);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="history-demand">
      <p className="small muted">Replays the people your cameras or PRD 1 counted coming in during a past period.</p>
      <div className="settings-grid">
        <Field label="From"><input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
        <Field label="To"><input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
        <div className="field-action">
          <button type="button" className="btn" disabled={!start || !end || busy} onClick={load}>
            {busy ? <span className="spin" /> : <CalendarClock />}Load arrivals
          </button>
        </div>
      </div>
      {count > 0 && <span className="chip ok">{count.toLocaleString()} arrivals loaded</span>}
    </div>
  );
}

function ParamField({ name, value, onChange }: { name: string; value: unknown; onChange: (v: unknown) => void }) {
  const spec = PARAMS[name];
  const label = spec?.label ?? words(name);
  if (spec?.options && typeof value === "string") {
    return (
      <Field label={label} hint={spec.hint}>
        <select value={value} onChange={(e) => onChange(e.target.value)}>
          {spec.options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          {!spec.options.some(([v]) => v === value) && <option value={value}>{value}</option>}
        </select>
      </Field>
    );
  }
  if (typeof value === "boolean") {
    return <label className="row small check-field"><input type="checkbox" checked={value} onChange={(e) => onChange(e.target.checked)} />{label}</label>;
  }
  if (typeof value === "number") {
    return (
      <Field label={label} hint={spec?.hint}>
        <NumberInput value={value} step={spec?.step} min={spec?.min} max={spec?.max} suffix={spec?.suffix} onCommit={onChange} />
      </Field>
    );
  }
  return <Field label={label} hint={spec?.hint}><input value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} /></Field>;
}

/** The scenario form, in plain words (SPEC_DESIGN §10): basics, who comes, staff, then service times under Advanced. */
export function ScenarioSettings({
  scenario, template, cfg, setCfg, optionId, setOptionId, baseline, setBaseline, options, scenarios, readOnly, changed, saving, onSave, onReset,
}: {
  scenario: Scenario; template: SimTemplate | undefined; cfg: ScenarioCfg; setCfg: SetCfg;
  optionId: string; setOptionId: (v: string) => void; baseline: string; setBaseline: (v: string) => void;
  options: Option[]; scenarios: Scenario[]; readOnly: boolean; changed: boolean; saving: boolean; onSave: () => void; onReset: () => void;
}) {
  const d = cfg.demand;
  const start = d.start_time || "00:00";
  const segs = d.segments ?? [];
  const roles = Object.keys(cfg.staffing?.counts ?? {});
  const shiftRoles = [...new Set((cfg.staffing?.shifts ?? []).map((s) => s.role))];
  const setDemand = (patch: Partial<Demand>) => setCfg((c) => ({ ...c, demand: { ...c.demand, ...patch } }));
  const setSeg = (i: number, patch: Partial<RateSegment>) =>
    setCfg((c) => ({ ...c, demand: { ...c.demand, segments: (c.demand.segments ?? []).map((s, k) => (k === i ? { ...s, ...patch } : s)) } }));
  const setMode = (mode: Demand["mode"]) => setCfg((c) => {
    const dem = c.demand;
    if (mode === "window") {
      return { ...c, demand: { ...dem, mode, total: dem.total ?? 200, window_start_min: dem.window_start_min ?? 0, window_end_min: dem.window_end_min ?? 60 } };
    }
    if (mode === "rate_table" && !(dem.segments ?? []).length) {
      return { ...c, demand: { ...dem, mode, segments: [{ start_min: 0, end_min: Math.min(60, c.duration_min), rate_per_h: 30 }] } };
    }
    return { ...c, demand: { ...dem, mode } };
  });
  const addSeg = () => setCfg((c) => {
    const list = c.demand.segments ?? [];
    const last = list[list.length - 1];
    const from = last?.end_min ?? 0;
    return { ...c, demand: { ...c.demand, segments: [...list, { start_min: from, end_min: from + 60, rate_per_h: last?.rate_per_h ?? 30 }] } };
  });
  const params = Object.entries(cfg.params ?? {});
  const services = Object.entries(cfg.service ?? {});

  return (
    <Section className="sim-settings" title="Scenario settings" subtitle={template?.description}
      actions={!readOnly && changed ? <>
        <button type="button" className="btn ghost sm" onClick={onReset}><RotateCcw />Undo changes</button>
        <button type="button" className="btn sm" onClick={onSave} disabled={saving}>{saving ? <span className="spin" /> : <Save />}Save</button>
      </> : undefined}>
      {readOnly && <div className="info-box small">You can look at these settings; changing and running scenarios needs planner, manager or admin rights.</div>}
      <fieldset className="sim-fieldset" disabled={readOnly}>
        <div className="settings-block">
          <h3>The basics</h3>
          <div className="settings-grid">
            <Field label="Floor plan" hint="The layout option this scenario runs on.">
              <select value={optionId} onChange={(e) => setOptionId(e.target.value)}>
                {options.map((o) => <option key={o.id} value={o.id}>{optionLabel(o)}</option>)}
              </select>
            </Field>
            <Field label="Compare against" hint="Results then show the difference to that scenario.">
              <select value={baseline} onChange={(e) => setBaseline(e.target.value)}>
                <option value="">Nothing</option>
                {scenarios.filter((s) => s.id !== scenario.id).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </Field>
            <Field label="How long" hint="Simulated time.">
              <NumberInput value={cfg.duration_min} min={10} max={1440} step={10} suffix="min" onCommit={(v) => setCfg((c) => ({ ...c, duration_min: v }))} />
            </Field>
            <Field label="Warm-up" hint="Not counted, so the place can fill up first.">
              <NumberInput value={cfg.warmup_min} min={0} max={Math.max(0, cfg.duration_min - 1)} step={5} suffix="min" onCommit={(v) => setCfg((c) => ({ ...c, warmup_min: v }))} />
            </Field>
            <Field label="Runs" hint="Each run has different random arrivals; more runs give tighter ranges.">
              <NumberInput value={cfg.seeds} min={1} max={50} step={1} onCommit={(v) => setCfg((c) => ({ ...c, seeds: Math.round(v) }))} />
            </Field>
          </div>
        </div>

        <div className="settings-block">
          <h3><Users aria-hidden="true" />Who comes</h3>
          <div className="row wrap demand-head">
            <Segmented label="How arrivals are described" value={d.mode} onChange={setMode} options={[
              { id: "rate_table", label: "People per hour" },
              { id: "window", label: "A crowd in a time window" },
              { id: "history", label: "Recorded arrivals" },
            ]} />
            <label className="clock-field">
              <span>Clock starts at</span>
              <input type="time" value={start} onChange={(e) => e.target.value && setDemand({ start_time: e.target.value })} />
            </label>
          </div>
          {d.mode === "rate_table" && (
            <div className="segments">
              {segs.map((sg, i) => (
                <div key={i} className="seg-row">
                  <span className="seg-clock mono">{clockAdd(start, sg.start_min)}–{clockAdd(start, sg.end_min)}</span>
                  <label className="seg-field"><span>From minute</span>
                    <NumberInput value={sg.start_min} min={0} step={5} onCommit={(v) => setSeg(i, { start_min: v })} /></label>
                  <label className="seg-field"><span>to</span>
                    <NumberInput value={sg.end_min} min={1} step={5} onCommit={(v) => setSeg(i, { end_min: v })} /></label>
                  <label className="seg-field rate"><span>People</span>
                    <NumberInput value={sg.rate_per_h} min={0} step={5} suffix="per hour" onCommit={(v) => setSeg(i, { rate_per_h: v })} /></label>
                  {!readOnly && segs.length > 1 && (
                    <IconButton icon={<X />} label="Remove this period" variant="ghost" size="sm"
                      onClick={() => setDemand({ segments: segs.filter((_, k) => k !== i) })} />
                  )}
                </div>
              ))}
              {!readOnly && <button type="button" className="btn sm ghost add-seg" onClick={addSeg}><Plus />Add a period</button>}
            </div>
          )}
          {d.mode === "window" && (
            <div className="settings-grid">
              <Field label="Guests"><NumberInput value={Number(d.total ?? 0)} min={0} step={10} suffix="people" onCommit={(v) => setDemand({ total: Math.round(v) })} /></Field>
              <Field label={`Arriving from (${clockAdd(start, Number(d.window_start_min ?? 0))})`}>
                <NumberInput value={Number(d.window_start_min ?? 0)} min={0} step={5} suffix="min" onCommit={(v) => setDemand({ window_start_min: v })} />
              </Field>
              <Field label={`Until (${clockAdd(start, Number(d.window_end_min ?? 60))})`}>
                <NumberInput value={Number(d.window_end_min ?? 60)} min={0} step={5} suffix="min" onCommit={(v) => setDemand({ window_end_min: v })} />
              </Field>
              <Field label="Spread">
                <select value={d.shape ?? "uniform"} onChange={(e) => setDemand({ shape: e.target.value })}>
                  {SHAPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </Field>
            </div>
          )}
          {d.mode === "history" && (
            <HistoryDemand spaceId={scenario.space_id} count={d.arrivals_min?.length ?? 0}
              onLoaded={(dem) => setCfg((c) => ({ ...c, demand: dem }))} />
          )}
        </div>

        {roles.length > 0 && (
          <div className="settings-block">
            <h3><UserRound aria-hidden="true" />Staff on duty</h3>
            <div className="settings-grid staff-grid">
              {roles.map((r) => (
                <Field key={r} label={words(r)}>
                  <NumberInput value={cfg.staffing.counts[r]} min={0} max={200} step={1} suffix="people"
                    onCommit={(v) => setCfg((c) => ({ ...c, staffing: { ...c.staffing, counts: { ...c.staffing.counts, [r]: Math.round(v) } } }))} />
                </Field>
              ))}
            </div>
            {shiftRoles.length > 0 && <p className="small muted">Shifts are set for {shiftRoles.map(words).join(", ")}; they override these numbers while they run.</p>}
          </div>
        )}

        {(services.length > 0 || params.length > 0) && (
          <details className="settings-advanced">
            <summary><SlidersHorizontal aria-hidden="true" />Advanced: service times and model settings</summary>
            {services.length > 0 && (
              <div className="settings-block">
                <h3>How long things take</h3>
                <div className="service-list">
                  {services.map(([k, v]) => (
                    <div key={k} className="service-row">
                      <div className="service-name">
                        <b>{serviceLabel(k)}</b>
                        <span className="small muted">{describeDist(v)}</span>
                      </div>
                      <DistEditor value={v} onChange={(nv) => setCfg((c) => ({ ...c, service: { ...c.service, [k]: nv } }))} />
                    </div>
                  ))}
                </div>
              </div>
            )}
            {params.length > 0 && (
              <div className="settings-block">
                <h3>Model settings</h3>
                <div className="settings-grid">
                  {params.map(([k, v]) => (
                    <ParamField key={k} name={k} value={v} onChange={(nv) => setCfg((c) => ({ ...c, params: { ...c.params, [k]: nv } }))} />
                  ))}
                </div>
              </div>
            )}
          </details>
        )}
      </fieldset>
      {!readOnly && <p className="small muted settings-foot">Running the scenario saves your changes first.</p>}
    </Section>
  );
}
