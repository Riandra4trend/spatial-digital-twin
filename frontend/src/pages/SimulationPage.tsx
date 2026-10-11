import { ChartNoAxesCombined, Ellipsis, History, ListChecks, MessageCircleQuestion, Play, Plus, ScanLine, Sparkles, Trash2, Undo2 } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { api } from "../api/client";
import type { Option, Scenario, SimTemplate, SimulationRun, Space, Twin } from "../api/types";
import { SpaceShell } from "../components/SpaceShell";
import { Chip, Confirm, EmptyState, ErrorBox, Loading, Popover, Section, Skeleton, StatusBadge, Tabs } from "../components/ui";
import { fmtAgo, plural } from "../lib/format";
import { useAsync, usePoll } from "../lib/hooks";
import { fmtKpi, pickHeadline, unitText, type SimResults } from "../sim/kpis";
import { NewScenarioDialog } from "../sim/NewScenario";
import { RunProgress } from "../sim/RunProgress";
import { RunResults } from "../sim/RunResults";
import { optionLabel } from "../sim/scenario";
import { ScenarioSettings, type ScenarioCfg } from "../sim/ScenarioSettings";
import { WhatIf } from "../sim/WhatIf";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import "../sim/sim.css";

const isWhatIf = (s: Scenario) => s.name.startsWith("What-if:");
const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

/** One line per earlier run: when, status and its first headline number. */
function runLine(r: SimulationRun): string | null {
  const res = r.results as SimResults | null;
  if (!res?.kpis) return null;
  const [key] = pickHeadline(res.template, res.kpis, 1);
  const k = key ? res.kpis[key] : null;
  return k ? `${k.label}: ${fmtKpi(k.median, k.unit ?? "")}${unitText(k.unit ?? "")}` : null;
}

function ScenarioView({ scenario, templates, options, scenarios, onChanged, onDeleted, onNew }: {
  scenario: Scenario; templates: SimTemplate[]; options: Option[]; scenarios: Scenario[]; onChanged: () => void; onDeleted: () => void; onNew: () => void;
}) {
  const canRun = useAuth((s) => s.can("sim:run"));
  const [cfg, setCfg] = useState<ScenarioCfg>(() => clone(scenario.config) as ScenarioCfg);
  const [optionId, setOptionId] = useState(scenario.option_id);
  const [baseline, setBaseline] = useState(scenario.baseline_scenario_id || "");
  const [saving, setSaving] = useState(false);
  const [starting, setStarting] = useState(false);
  const [viewId, setViewId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const runs = useAsync(() => api.get<SimulationRun[]>(`/scenarios/${scenario.id}/runs`), [scenario.id]);
  const latest = runs.data?.[0] ?? null;
  const shown = (viewId ? runs.data?.find((r) => r.id === viewId) : null) ?? latest;
  const active = !!latest && ["queued", "running"].includes(latest.status);
  const settle = useRef(0);
  // The run turns "done" a moment before its summary and baseline comparison are stored: re-read it a few times.
  const unsettled = !!latest && latest.status === "done" && !latest.summary && settle.current < 3;
  usePoll(async () => {
    if (!latest) return;
    if (!active) settle.current += 1;
    const fresh = await api.get<SimulationRun>(`/runs/${latest.id}`);
    runs.setData((runs.data ?? []).map((r) => (r.id === fresh.id ? fresh : r)));
  }, 1500, active || unsettled);

  const tpl = templates.find((t) => t.id === scenario.template);
  const option = options.find((o) => o.id === optionId);
  const baselineScenario = scenarios.find((s) => s.id === baseline);
  const changed = JSON.stringify(cfg) !== JSON.stringify(scenario.config) || optionId !== scenario.option_id
    || baseline !== (scenario.baseline_scenario_id || "");

  const save = async (quiet = false) => {
    setSaving(true);
    try {
      const s = await api.patch<Scenario>(`/scenarios/${scenario.id}`, { config: cfg, option_id: optionId, baseline_scenario_id: baseline || "" });
      setCfg(clone(s.config) as ScenarioCfg);
      if (!quiet) toast.success("Scenario saved.");
      onChanged();
      return true;
    } catch (e) {
      toast.error(e);
      return false;
    } finally {
      setSaving(false);
    }
  };
  const run = async () => {
    setStarting(true);
    try {
      if (changed && !(await save(true))) return;
      await api.post(`/scenarios/${scenario.id}/runs`, { seeds: cfg.seeds });
      settle.current = 0;
      setViewId(null);
      runs.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setStarting(false);
    }
  };
  const reset = () => {
    setCfg(clone(scenario.config) as ScenarioCfg);
    setOptionId(scenario.option_id);
    setBaseline(scenario.baseline_scenario_id || "");
  };

  const earlier = (runs.data ?? []).slice(0, 8);
  return (
    <div className="stack">
      <div className="scenario-head">
        <div className="scenario-title">
          <h2>{scenario.name}</h2>
          <div className="cluster">
            {tpl && <Chip icon={<ChartNoAxesCombined />}>{tpl.name}</Chip>}
            {option && <span className="small muted">on “{optionLabel(option)}”</span>}
            {baselineScenario && <span className="small muted">· compared with “{baselineScenario.name}”</span>}
          </div>
        </div>
        {canRun && (
          <div className="page-actions">
            <button type="button" className="btn" onClick={onNew}><Plus />New scenario</button>
            <Popover align="end" role="menu" label="Scenario actions" trigger={<button type="button" className="btn icon ghost" aria-label="More scenario actions"><Ellipsis /></button>}>
              {(close) => (
                <div className="menu">
                  <button type="button" className="menu-item danger" onClick={() => { close(); setDeleting(true); }}><Trash2 />Delete scenario</button>
                </div>
              )}
            </Popover>
            <button type="button" className="btn primary" onClick={run} disabled={active || starting}>
              {starting ? <span className="spin" /> : <Play />}{latest ? "Run again" : "Run simulation"}
            </button>
          </div>
        )}
      </div>

      {!runs.data && runs.loading ? (
        <div className="card stack" aria-busy="true"><Skeleton height={22} width="30%" /><div className="sim-headline">{[0, 1, 2, 3].map((i) => <Skeleton key={i} height={104} radius={16} />)}</div></div>
      ) : runs.error && !runs.data ? (
        <ErrorBox error={runs.error} retry={runs.reload} />
      ) : active && latest ? (
        <RunProgress run={latest} onCancelled={runs.reload} />
      ) : shown?.status === "done" ? (
        <RunResults run={shown} meta={shown.id !== latest?.id && (
          <button type="button" className="btn ghost sm" onClick={() => setViewId(null)}><Undo2 />Back to the latest run</button>
        )} />
      ) : shown ? (
        <div className="error-box" role="alert">
          {shown.status === "cancelled" ? "This run was cancelled." : `This run stopped: ${shown.error ?? "unknown error"}.`}
          {canRun && " Adjust the settings below and run it again."}
        </div>
      ) : (
        <div className="card">
          <EmptyState art="chart" title="Run it to see what happens">
            {canRun ? "Press Run simulation: you get throughput, waits, queues, people lost and crowded spots — as honest ranges over several random runs."
              : "Nobody has run this scenario yet."}
          </EmptyState>
        </div>
      )}

      <ScenarioSettings scenario={scenario} template={tpl} cfg={cfg} setCfg={setCfg} optionId={optionId} setOptionId={setOptionId}
        baseline={baseline} setBaseline={setBaseline} options={options} scenarios={scenarios} readOnly={!canRun}
        changed={changed} saving={saving} onSave={() => void save()} onReset={reset} />

      {earlier.length > 1 && (
        <Section title={<><History />Earlier runs</>} subtitle="Pick one to see its results again.">
          <ul className="run-list">
            {earlier.map((r) => {
              const isShown = r.id === shown?.id;
              const line = runLine(r);
              return (
                <li key={r.id} className={isShown ? "shown" : undefined}>
                  <span className="small nowrap">{fmtAgo(r.created_at)}</span>
                  <StatusBadge status={r.status} />
                  <span className="small muted grow">{line ?? `${plural(r.seeds, "run")}`}</span>
                  {r.status === "done" && !isShown && <button type="button" className="btn ghost sm" onClick={() => setViewId(r.id)}>View</button>}
                  {isShown && <span className="chip holo">Showing</span>}
                </li>
              );
            })}
          </ul>
        </Section>
      )}

      {deleting && (
        <Confirm danger title="Delete this scenario?" confirmLabel="Delete" onClose={() => setDeleting(false)}
          text={<>“{scenario.name}” and its {plural(runs.data?.length ?? 0, "run")} will be removed. The floor plan stays as it is.</>}
          onConfirm={async () => {
            await api.del(`/scenarios/${scenario.id}`);
            toast.success(`“${scenario.name}” is deleted.`);
            onDeleted();
          }} />
      )}
    </div>
  );
}

/** What-if simulation for a space: scenario results first, the settings below, and plain-language questions. */
export default function SimulationPage() {
  const { spaceId = "" } = useParams();
  const canRun = useAuth((s) => s.can("sim:run"));
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "whatif" ? "whatif" : "scenario";
  const setTab = (t: "scenario" | "whatif") => setParams((prev) => {
    const next = new URLSearchParams(prev);
    if (t === "whatif") next.set("tab", "whatif");
    else next.delete("tab");
    return next;
  }, { replace: true });

  const space = useAsync(() => api.get<Space>(`/spaces/${spaceId}`), [spaceId]);
  const twins = useAsync(() => api.get<Twin[]>(`/spaces/${spaceId}/twins`), [spaceId]);
  const twin = twins.data?.find((t) => t.status === "published") ?? null;
  const options = useAsync(async () => (twin ? api.get<Option[]>(`/twins/${twin.id}/options`) : []), [twin?.id]);
  const templates = useAsync(() => api.get<SimTemplate[]>("/simulation/templates"), []);
  const scenarios = useAsync(() => api.get<Scenario[]>(`/spaces/${spaceId}/scenarios`), [spaceId]);
  const [sel, setSel] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [showWhatIfs, setShowWhatIfs] = useState(false);

  const all = useMemo(() => scenarios.data ?? [], [scenarios.data]);
  const named = all.filter((s) => !isWhatIf(s));
  const whatIfs = all.filter(isWhatIf);
  const pills = showWhatIfs ? all : named;
  const scenario = all.find((s) => s.id === sel) ?? named[0] ?? all[0] ?? null;

  if (space.error) {
    return <div className="page"><ErrorBox error={space.error} retry={space.reload} /></div>;
  }

  let body;
  const loadingCore = !space.data || (!twins.data && twins.loading) || (!templates.data && templates.loading) || (!scenarios.data && scenarios.loading)
    || (!!twin && !options.data && options.loading);
  if (templates.error || twins.error || scenarios.error || options.error) {
    const err = templates.error ?? twins.error ?? scenarios.error ?? options.error;
    body = <ErrorBox error={err} retry={() => { templates.reload(); twins.reload(); scenarios.reload(); options.reload(); }} />;
  } else if (loadingCore) {
    body = <Loading what="Loading the simulator" />;
  } else if (!twin) {
    body = (
      <div className="card">
        <EmptyState art="chart" title="Publish a twin to simulate"
          actions={<>
            <Link className="btn primary" to={`/spaces/${spaceId}/capture`}><ScanLine />Capture the space</Link>
            <Link className="btn" to={`/spaces/${spaceId}`}>Go to the overview</Link>
          </>}>
          Simulations run on a floor plan of this space. Capture it (or draw it), publish the twin, then come back to test busy days.
        </EmptyState>
      </div>
    );
  } else {
    const opts = options.data ?? [];
    const tpls = templates.data ?? [];
    body = (
      <>
        <div className="tab-row">
          <Tabs value={tab} onChange={setTab} tabs={[
            { id: "scenario", label: "Scenarios", icon: <ListChecks /> },
            { id: "whatif", label: "Ask a what-if question", icon: <MessageCircleQuestion /> },
          ]} />
        </div>
        {tab === "whatif" ? (
          <WhatIf space={space.data!} options={opts} scenarios={named} questions={whatIfs} onDone={scenarios.reload} />
        ) : (
          <>
            {(pills.length > 1 || whatIfs.length > 0) && (
              <div className="scenario-bar">
                <div className="scenario-pills scroll-x" role="group" aria-label="Scenarios">
                  {pills.map((s) => (
                    <button key={s.id} type="button" className={`scenario-pill${s.id === scenario?.id ? " active" : ""}`}
                      aria-pressed={s.id === scenario?.id} onClick={() => setSel(s.id)}>
                      {isWhatIf(s) && <Sparkles />}<span>{isWhatIf(s) ? s.name.slice("What-if:".length).trim() : s.name}</span>
                    </button>
                  ))}
                </div>
                <div className="scenario-bar-actions">
                  {whatIfs.length > 0 && (
                    <button type="button" className="btn ghost sm" onClick={() => setShowWhatIfs((v) => !v)}>
                      <Sparkles />{showWhatIfs ? "Hide questions" : `${whatIfs.length} what-if ${whatIfs.length === 1 ? "question" : "questions"}`}
                    </button>
                  )}
                </div>
              </div>
            )}
            {scenario ? (
              <ScenarioView key={scenario.id} scenario={scenario} templates={tpls} options={opts} scenarios={all}
                onChanged={scenarios.reload} onDeleted={() => { setSel(null); scenarios.reload(); }} onNew={() => setCreating(true)} />
            ) : (
              <div className="card">
                <EmptyState art="chart" title="No scenarios yet"
                  actions={canRun && <button type="button" className="btn primary" onClick={() => setCreating(true)}><Plus />New scenario</button>}>
                  A scenario is a floor plan plus who comes, who works and how long things take. Make one to test a busy day before it happens.
                </EmptyState>
              </div>
            )}
          </>
        )}
        {creating && (
          <NewScenarioDialog space={space.data!} templates={tpls} options={opts} onClose={() => setCreating(false)}
            onCreated={(s) => { setSel(s.id); scenarios.reload(); }} />
        )}
      </>
    );
  }

  return <SpaceShell space={space.data} active="simulation">{body}</SpaceShell>;
}
