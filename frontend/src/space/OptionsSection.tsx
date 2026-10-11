import { ArrowRight, Copy, Ellipsis, FileText, GitCompareArrows, Plus, Trash2, WandSparkles } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, download, waitForJob } from "../api/client";
import type { Option, Space, Twin } from "../api/types";
import { Chip, Confirm, EmptyState, ErrorBox, Field, Modal, Popover, Progress, Section, Skeleton, StatusBadge } from "../components/ui";
import { fmtAgo, fmtNum, plural } from "../lib/format";
import { useLibrary, type AsyncState } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";

function IssuesChip({ o }: { o: Option }) {
  const v = o.metrics?.violations;
  if (!v) return <Chip>No check yet</Chip>;
  if (v.errors) return <Chip tone="err">{plural(v.errors, "issue")}</Chip>;
  if (v.warnings) return <Chip tone="warn">{plural(v.warnings, "warning")}</Chip>;
  return <Chip tone="ok">All checks pass</Chip>;
}

function OptionCard({ o, picked, onPick, onChanged, onDelete, index }: {
  o: Option; picked: boolean; onPick: () => void; onChanged: () => void; onDelete: () => void; index: number;
}) {
  const can = useAuth((s) => s.can);
  const duplicate = async () => {
    try {
      const d = await api.post<Option>(`/options/${o.id}/duplicate`, {});
      toast.success(`Created ${d.name}`);
      onChanged();
    } catch (e) {
      toast.error(e);
    }
  };
  const m = o.metrics;
  return (
    <article className={`card option-card${picked ? " picked" : ""}`} style={{ ["--i" as string]: index }}>
      <div className="option-top">
        <label className="option-pick" title={picked ? "Remove from the comparison" : "Add to the comparison"}>
          <input type="checkbox" checked={picked} onChange={onPick} aria-label={`Compare ${o.name}`} />
        </label>
        <Link to={`/options/${o.id}`} className="option-name">{o.name}</Link>
        {can("option:edit") && (
          <Popover role="menu" align="end" label={`${o.name} actions`} trigger={<button type="button" className="btn ghost icon sm" aria-label={`More actions for ${o.name}`}><Ellipsis /></button>}>
            {(close) => (
              <div className="menu">
                <button type="button" className="menu-item" onClick={() => { close(); void duplicate(); }}><Copy />Duplicate</button>
                {!o.is_baseline && <button type="button" className="menu-item danger" onClick={() => { close(); onDelete(); }}><Trash2 />Delete…</button>}
              </div>
            )}
          </Popover>
        )}
      </div>
      <div className="cluster">
        {o.is_baseline && !/as[\s-]?built/i.test(o.name) && <Chip tone="sunset">As-built</Chip>}
        <StatusBadge status={o.status} />
        <IssuesChip o={o} />
      </div>
      <dl className="option-stats">
        <div><dt>Capacity</dt><dd className="mono">{m ? m.capacity.total : "–"}</dd></div>
        <div><dt>Free floor</dt><dd className="mono">{m ? `${fmtNum(m.free_area_m2, 1)} m²` : "–"}</dd></div>
      </dl>
      <div className="option-foot">
        <span className="small muted">v{o.version} · {fmtAgo(o.updated_at)}</span>
        <Link className="btn sm" to={`/options/${o.id}`}>Open<ArrowRight /></Link>
      </div>
    </article>
  );
}

/** Layout options of the twin as cards, with the compare picker (2–4), report, auto-generate and new option. */
export function OptionsSection({ space, twin, options }: { space: Space; twin: Twin; options: AsyncState<Option[]> }) {
  const nav = useNavigate();
  const can = useAuth((s) => s.can);
  const [picked, setPicked] = useState<string[]>([]);
  const [newOpt, setNewOpt] = useState(false);
  const [gen, setGen] = useState(false);
  const [del, setDel] = useState<Option | null>(null);
  const list = (options.data || []).filter((o) => !o.is_temporary);
  const toggle = (id: string) => {
    if (!picked.includes(id) && picked.length >= 4) {
      toast.info("Compare up to 4 options at a time");
      return;
    }
    setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));
  };
  const subtitle = picked.length >= 2 ? `${picked.length} picked for comparison` : picked.length === 1 ? "Pick one more to compare" : "Tick 2–4 options to compare them side by side.";
  return (
    <Section id="options" title="Layout options" subtitle={subtitle} actions={<>
      <button type="button" className="btn" disabled={picked.length < 2} onClick={() => nav(`/twins/${twin.id}/compare?ids=${picked.join(",")}`)}>
        <GitCompareArrows />Compare{picked.length ? ` (${picked.length})` : ""}
      </button>
      {can("export") && picked.length > 0 && (
        <button type="button" className="btn" onClick={() => download("/options/report", "options-report.pdf", { method: "POST", body: { option_ids: picked } }).catch(toast.error)}>
          <FileText />Report PDF
        </button>
      )}
      {can("option:edit") && <button type="button" className="btn holo" onClick={() => setGen(true)}><WandSparkles />Auto-generate</button>}
      {can("option:edit") && <button type="button" className="btn" onClick={() => setNewOpt(true)}><Plus />New option</button>}
    </>}>
      <ErrorBox error={options.error} retry={options.reload} />
      {options.loading && !options.data ? (
        <div className="option-grid">{[0, 1].map((i) => <Skeleton key={i} height={196} radius={16} />)}</div>
      ) : list.length === 0 ? (
        <EmptyState art="twin" title="No layout options yet" actions={can("option:edit") ? <button type="button" className="btn" onClick={() => setNewOpt(true)}><Plus />New option</button> : undefined}>
          Options are alternative layouts of this twin you can edit, check and compare.
        </EmptyState>
      ) : (
        <div className="option-grid stagger">
          {list.map((o, i) => (
            <OptionCard key={o.id} o={o} index={i} picked={picked.includes(o.id)} onPick={() => toggle(o.id)} onChanged={options.reload} onDelete={() => setDel(o)} />
          ))}
        </div>
      )}
      {newOpt && <NewOptionDialog twin={twin} options={list} onClose={() => setNewOpt(false)} onCreated={(o) => nav(`/options/${o.id}`)} />}
      {gen && <GenerateDialog space={space} twin={twin} options={list} onClose={() => setGen(false)} onDone={options.reload} />}
      {del && (
        <Confirm title="Delete option" danger confirmLabel="Delete" onClose={() => setDel(null)} text={<p>Delete “{del.name}” and its version history?</p>}
          onConfirm={async () => {
            await api.del(`/options/${del.id}`);
            setPicked((p) => p.filter((x) => x !== del.id));
            options.reload();
          }} />
      )}
    </Section>
  );
}

function NewOptionDialog({ twin, options, onClose, onCreated }: { twin: Twin; options: Option[]; onClose: () => void; onCreated: (o: Option) => void }) {
  const [name, setName] = useState(`Option ${String.fromCharCode(65 + Math.min(options.length, 25))}`);
  const [parent, setParent] = useState(options.find((o) => o.is_baseline)?.id || options[0]?.id || "");
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setBusy(true);
    try {
      onCreated(await api.post<Option>(`/twins/${twin.id}/options`, { name: name.trim(), parent_option_id: parent || null }));
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  };
  return (
    <Modal title="New option" size="sm" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={busy || !name.trim()} onClick={create}>{busy ? <span className="spin" /> : <Plus />}Create</button>
    </>}>
      <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} autoFocus onKeyDown={(e) => e.key === "Enter" && name.trim() && void create()} /></Field>
      {options.length > 0 && (
        <Field label="Start from" hint="The new option begins as a copy of this one.">
          <select value={parent} onChange={(e) => setParent(e.target.value)}>
            {options.map((o) => <option key={o.id} value={o.id}>{o.name}{o.is_baseline ? " (as-built)" : ""}</option>)}
          </select>
        </Field>
      )}
    </Modal>
  );
}

function GenerateDialog({ space, twin, options, onClose, onDone }: { space: Space; twin: Twin; options: Option[]; onClose: () => void; onDone: () => void }) {
  const lib = useLibrary(space.type);
  const items = (lib.data || []).filter((i) => i.seats > 0 || ["shelf", "rack", "desk"].includes(i.category));
  const [itemId, setItemId] = useState("");
  const [aisle, setAisle] = useState(1.2);
  const [keep, setKeep] = useState(false);
  const [base, setBase] = useState(options.find((o) => o.is_baseline)?.id || options[0]?.id || "");
  const [progress, setProgress] = useState<{ p: number; msg: string | null } | null>(null);
  useEffect(() => {
    if (!itemId && items[0]) setItemId(items[0].id);
  }, [items, itemId]);
  const run = async () => {
    try {
      const r = await api.post(`/twins/${twin.id}/options/generate`, { library_id: itemId, min_aisle: aisle, keep_existing: keep, n_options: 3, base_option_id: base || null });
      setProgress({ p: 0, msg: "Queued" });
      const job = await waitForJob(r.job_id, (p, msg) => setProgress({ p, msg }));
      if (job.status !== "done") throw new Error(job.error || "Generation failed");
      toast.success(`Generated ${plural(job.result?.options?.length ?? 0, "option")}`);
      onDone();
      onClose();
    } catch (e) {
      toast.error(e);
      setProgress(null);
    }
  };
  return (
    <Modal title={<span className="row"><WandSparkles className="text-holo" />Auto-generate options</span>} onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Close</button>
      <button type="button" className="btn holo" disabled={!itemId || !!progress} onClick={run}>{progress ? <span className="spin" /> : <WandSparkles />}Generate 3 options</button>
    </>}>
      <p className="muted small">The optimiser places as many items as fit with the aisle you set, keeps doors and exits clear, and repairs the result until accessibility and egress checks pass.</p>
      <Field label="Item to place">
        <select value={itemId} onChange={(e) => setItemId(e.target.value)} disabled={!items.length}>
          {!items.length && <option value="">Loading the library…</option>}
          {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
        </select>
      </Field>
      <div className="grid2">
        <Field label="Minimum aisle (m)"><input type="number" step={0.1} min={0.6} max={4} value={aisle} onChange={(e) => setAisle(Number(e.target.value))} /></Field>
        <Field label="Starting layout">
          <select value={base} onChange={(e) => setBase(e.target.value)}>{options.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}</select>
        </Field>
      </div>
      <label className="row small"><input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />Keep existing items of this category</label>
      {progress && <Progress value={progress.p} label={progress.msg} shimmer />}
    </Modal>
  );
}
