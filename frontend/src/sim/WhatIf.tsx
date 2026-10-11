import { CircleAlert, History, Layers, Sparkles, UserRound, Wand2 } from "lucide-react";
import { useRef, useState } from "react";

import { ApiError, api } from "../api/client";
import type { Option, Scenario, SimulationRun, Space } from "../api/types";
import { Orbi } from "../components/brand";
import { Chip, Field, Section, errorText } from "../components/ui";
import { fmtAgo } from "../lib/format";
import { usePoll } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { RunProgress } from "./RunProgress";
import { RunResults } from "./RunResults";
import { optionLabel } from "./scenario";

interface WhatIfAnswer {
  run_id: string;
  baseline_run_id?: string;
  scenario_id?: string;
  option_id?: string;
  explanation?: string | null;
  engine?: string | null;
  scenario_changes?: string[];
  layout_edits?: { ok: boolean; message: string }[];
}

const SUGGESTIONS: Record<string, string[]> = {
  cafe: ["What if I add 1 more barista?", "What if 200 customers come?", "What if I add 4 tables?"],
  restaurant: ["What if I add 1 more waiter?", "What if 150 guests come?", "What if I add 4 tables?"],
  retail: ["What if we add 1 more cashier?", "What if 400 customers come?"],
  event: ["What if 400 guests come?", "What if I add 4 tables?"],
  warehouse: ["What if we add 2 more pickers?", "What if 1 more packer works?"],
};

/** Natural-language what-if (DT-FR-65): question → layout and staffing changes → both versions simulated → explained. */
export function WhatIf({ space, options, scenarios, questions, onDone }: {
  space: Space; options: Option[]; scenarios: Scenario[]; questions: Scenario[]; onDone: () => void;
}) {
  const canRun = useAuth((s) => s.can("sim:run"));
  const [text, setText] = useState("");
  const [opt, setOpt] = useState(() => options.find((o) => o.is_baseline)?.id ?? options[0]?.id ?? "");
  const [sc, setSc] = useState("");
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [answer, setAnswer] = useState<WhatIfAnswer | null>(null);
  const [run, setRun] = useState<SimulationRun | null>(null);
  const settle = useRef(0);
  const input = useRef<HTMLInputElement>(null);
  const optionId = opt || options.find((o) => o.is_baseline)?.id || options[0]?.id || "";

  const active = !!run && ["queued", "running"].includes(run.status);
  const unsettled = !!run && run.status === "done" && !run.summary && settle.current < 3;
  usePoll(async () => {
    if (!answer) return;
    if (!active) settle.current += 1;
    setRun(await api.get<SimulationRun>(`/runs/${answer.run_id}`));
  }, 1500, active || unsettled);

  const ask = async (question = text) => {
    const q = question.trim();
    if (!q || !optionId) return;
    setText(q);
    setAsking(true);
    setProblem(null);
    try {
      const r = await api.post<WhatIfAnswer>(`/spaces/${space.id}/what-if`, { text: q, option_id: optionId, scenario_id: sc || null });
      setAnswer(r);
      settle.current = 0;
      setRun(await api.get<SimulationRun>(`/runs/${r.run_id}`));
      onDone();
    } catch (e) {
      setProblem(e instanceof ApiError && e.status === 422 && /could not turn/i.test(e.message)
        ? "Hmm — I couldn't turn that into a change. Name the staff or furniture, like “add 4 tables” or “one more barista”, or how many people come."
        : errorText(e));
    } finally {
      setAsking(false);
    }
  };

  /** Show the latest run of an earlier question again. */
  const reopen = async (q: Scenario) => {
    setProblem(null);
    try {
      const runs = await api.get<SimulationRun[]>(`/scenarios/${q.id}/runs`);
      if (!runs.length) {
        setProblem("That question has no simulation yet.");
        return;
      }
      settle.current = 0;
      setText(q.name.slice("What-if:".length).trim());
      setAnswer({ run_id: runs[0].id, scenario_id: q.id });
      setRun(runs[0]);
    } catch (e) {
      setProblem(errorText(e));
    }
  };

  const ideas = SUGGESTIONS[space.type] ?? ["What if 100 people come?", "What if I add 4 tables?"];
  const failedEdits = (answer?.layout_edits ?? []).filter((a) => !a.ok);
  return (
    <div className="stack">
      <section className="card hero whatif-hero">
        <Orbi mood={asking || active ? "thinking" : problem ? "curious" : answer ? "happy" : "idle"} size={84} className="whatif-orbi" />
        <div className="whatif-main">
          <h2>Ask what would happen</h2>
          <p className="muted">Ask in plain words. It becomes layout and staffing changes, both versions are simulated with the same customers, and the difference is explained. The numbers always come from the simulator.</p>
          <form className="whatif-bar" onSubmit={(e) => { e.preventDefault(); void ask(); }}>
            <Sparkles className="whatif-spark" aria-hidden="true" />
            <input ref={input} value={text} onChange={(e) => setText(e.target.value)} placeholder={ideas[0]}
              aria-label="Your what-if question" disabled={!canRun || asking} maxLength={300} />
            <button type="submit" className="btn holo" disabled={!canRun || asking || !text.trim() || !optionId}>
              {asking ? <span className="spin" /> : <Wand2 />}Ask
            </button>
          </form>
          <div className="cluster whatif-ideas">
            {ideas.map((q) => (
              <button key={q} type="button" className="chip idea-chip" disabled={!canRun || asking} onClick={() => void ask(q)}>{q}</button>
            ))}
          </div>
          <div className="settings-grid whatif-options">
            <Field label="Floor plan">
              <select value={optionId} onChange={(e) => setOpt(e.target.value)} disabled={asking}>
                {options.map((o) => <option key={o.id} value={o.id}>{optionLabel(o)}</option>)}
              </select>
            </Field>
            <Field label="Start from">
              <select value={sc} onChange={(e) => setSc(e.target.value)} disabled={asking}>
                <option value="">A typical day</option>
                {scenarios.filter((s) => !s.name.startsWith("What-if:")).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </Field>
          </div>
          {!canRun && <div className="info-box small">Asking what-if questions needs planner, manager or admin rights.</div>}
          {problem && <div className="warn-box small" role="alert"><CircleAlert className="box-icon" />{problem}</div>}
        </div>
      </section>

      {answer && (answer.explanation || (answer.scenario_changes ?? []).length > 0 || (answer.layout_edits ?? []).length > 0) && (
        <section className="card whatif-answer">
          <h3>How I read it</h3>
          {answer.explanation && <p>{answer.explanation}</p>}
          <div className="cluster">
            {(answer.scenario_changes ?? []).map((c) => <Chip key={c} tone="holo" icon={<UserRound />}>{c}</Chip>)}
            {(answer.layout_edits ?? []).filter((a) => a.ok).map((a) => <Chip key={a.message} tone="sunset" icon={<Layers />}>{a.message}</Chip>)}
          </div>
          {failedEdits.map((a) => <div key={a.message} className="warn-box small">{a.message}</div>)}
        </section>
      )}

      {run && (active ? <RunProgress run={run} what="Simulating both versions" />
        : run.status === "done" ? <RunResults run={run} />
          : <div className="error-box" role="alert">This simulation {run.status === "cancelled" ? "was cancelled" : `stopped: ${run.error ?? "unknown error"}`}.</div>)}

      {questions.length > 0 && (
        <Section title={<><History />Earlier questions</>} subtitle="Open one to see its answer again.">
          <ul className="run-list">
            {questions.slice(0, 8).map((q) => {
              const shown = answer?.scenario_id === q.id;
              return (
                <li key={q.id} className={shown ? "shown" : undefined}>
                  <Sparkles className="text-holo" aria-hidden="true" />
                  <span className="grow">{q.name.slice("What-if:".length).trim()}</span>
                  <span className="small muted nowrap">{fmtAgo(q.created_at)}</span>
                  {shown ? <span className="chip holo">Showing</span>
                    : <button type="button" className="btn ghost sm" onClick={() => void reopen(q)}>Open</button>}
                </li>
              );
            })}
          </ul>
        </Section>
      )}
    </div>
  );
}
