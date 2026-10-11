import {
  Bot, Boxes, CircleCheck, CloudDownload, Cpu, Database, Download, Gpu, Layers3, MapPin, Mountain, PersonStanding, RotateCw, ScanFace,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";

import { ApiError, api } from "../api/client";
import { systemApi } from "../api/samples";
import type { Job } from "../api/types";
import { celebrate } from "../components/celebrate";
import { Chip, ErrorBox, ProgressRing, Section, Skeleton, errorText } from "../components/ui";
import { useAsync } from "../lib/hooks";
import { friendlyJobError, jobProgressText, useJob } from "../samples/jobs";
import { fmtLicence, fmtSizeMb } from "../samples/model";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { buildEngines, deviceLabel, isUsable, rawFlags, type Engine, type EngineIcon, type EngineStatus } from "./engines";

const ICONS: Record<EngineIcon, LucideIcon> = {
  gpu: Gpu, colmap: Boxes, cpu: Cpu, depth: Layers3, person: PersonStanding, face: ScanFace, mono: Mountain,
};

const STATUS_CHIP: Record<EngineStatus, { label: string; tone: "ok" | "warn" | "err" | "holo" | "default" }> = {
  ready: { label: "Ready", tone: "ok" },
  builtin: { label: "Built in", tone: "ok" },
  missing: { label: "Not installed", tone: "default" },
  needs_gpu: { label: "Needs a GPU", tone: "default" },
  needs_runtime: { label: "Needs onnxruntime", tone: "warn" },
  unknown: { label: "Not on this server", tone: "default" },
};

function EngineCard({ engine, isAdmin, downloadsAvailable, onInstalled }: {
  engine: Engine; isAdmin: boolean; downloadsAvailable: boolean; onInstalled: () => void;
}) {
  const [jobId, setJobId] = useState<string | null>(engine.activeJobId);
  const [starting, setStarting] = useState<string | null>(null);
  const card = useRef<HTMLDivElement>(null);
  const Icon = ICONS[engine.icon];
  // A download started elsewhere (another tab, before a reload) shows up in the model list: watch it here too.
  useEffect(() => {
    if (engine.activeJobId) setJobId((cur) => cur ?? engine.activeJobId);
  }, [engine.activeJobId]);

  const onFinish = useCallback((j: Job) => {
    if (j.status === "done") {
      const r = card.current?.getBoundingClientRect();
      celebrate(r ? { x: r.left + r.width / 2, y: r.top + 24 } : undefined);
      toast.success(`${engine.title} is installed.`);
    } else if (j.status === "failed") {
      toast.error(`${engine.title}: ${friendlyJobError(j.error) ?? "the download failed"}`);
    }
    setJobId(null);
    onInstalled();
  }, [engine.title, onInstalled]);
  const { job, error: pollError } = useJob(jobId, onFinish);

  const download = async (modelId: string) => {
    setStarting(modelId);
    try {
      const r = await systemApi.downloadModel(modelId);
      setJobId(r.job_id);
    } catch (e) {
      toast.error(e instanceof ApiError && e.status === 403 ? "Only admins can download models." : errorText(e));
    } finally {
      setStarting(null);
    }
  };

  const chip = STATUS_CHIP[engine.status];
  const usable = isUsable(engine.status);
  const busy = !!jobId;
  return (
    <div ref={card} className={`card engine-card${usable ? " ready" : ""}${busy ? " busy" : ""}`}>
      <div className="engine-head">
        <span className={`engine-icon ${usable ? "on" : ""}`} aria-hidden="true"><Icon /></span>
        <div className="engine-title">
          <h3>{engine.title}</h3>
          <div className="engine-meta">
            <Chip tone={busy ? "holo" : chip.tone} icon={usable ? <CircleCheck /> : undefined}>{busy ? "Installing" : chip.label}</Chip>
            {engine.licence && <span className="badge" title="Licence">{fmtLicence(engine.licence)}</span>}
          </div>
        </div>
      </div>
      <p className="engine-purpose">{engine.purpose}</p>
      {engine.detail && <span className="mono engine-detail" title={engine.detail}>{engine.detail}</span>}
      {(busy || (!usable && (engine.modelId || engine.hint || engine.lastError))) && (
        <div className="engine-foot">
          {busy ? (
            <div className="engine-progress" aria-live="polite">
              <ProgressRing value={job?.status === "running" ? job.progress : null} size={44} stroke={4} tone="holo" />
              <span className="small">{pollError ? errorText(pollError) : jobProgressText(job)}</span>
            </div>
          ) : engine.modelId && downloadsAvailable && isAdmin ? (
            <div className="cluster">
              <button type="button" className="btn holo sm" disabled={!!starting} onClick={() => download(engine.modelId!)}>
                {starting === engine.modelId ? <span className="spin" /> : <CloudDownload />}Download · {fmtSizeMb(engine.sizeMb)}
              </button>
              {engine.alt && (
                <button type="button" className="btn ghost sm" disabled={!!starting} onClick={() => download(engine.alt!.id)}>
                  {starting === engine.alt.id ? <span className="spin" /> : <Download />}{engine.alt.label} · {fmtSizeMb(engine.alt.sizeMb)}
                </button>
              )}
            </div>
          ) : engine.modelId && downloadsAvailable ? (
            <span className="small muted">An admin can install it here with one click ({fmtSizeMb(engine.sizeMb)}).</span>
          ) : (
            engine.hint && <span className="small muted">{engine.hint}</span>
          )}
          {!busy && engine.lastError && <span className="small text-err">Last try failed: {friendlyJobError(engine.lastError)}</span>}
          {!busy && engine.modelId && engine.hint && isAdmin && downloadsAvailable && <span className="small muted">{engine.hint}</span>}
        </div>
      )}
    </div>
  );
}

function EngineRoom() {
  const isAdmin = useAuth((s) => s.user?.role === "admin");
  const ready = useAsync(() => systemApi.ready(), []);
  const models = useAsync(() => systemApi.models(), []);
  const { hash } = useLocation();
  const section = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (hash === "#engine-room") section.current?.scrollIntoView({ block: "start" });
  }, [hash]);

  const { reload: reloadReady } = ready;
  const { reload: reloadModels } = models;
  const reloadAll = useCallback(() => {
    reloadReady();
    reloadModels();
  }, [reloadReady, reloadModels]);

  const caps = ready.data?.pipeline ?? null;
  const modelsMissing = models.error instanceof ApiError && models.error.status === 404;
  const engines = buildEngines(caps, models.data ?? null);
  const usable = engines.filter((e) => isUsable(e.status)).length;
  const flags = rawFlags(caps);
  const loading = (!ready.data && ready.loading) || (!models.data && models.loading);

  return (
    <div ref={section} id="engine-room" className="engine-room">
      <Section title="Engine room" subtitle="What this server can do right now — and what you can add with one click."
        actions={<button type="button" className="btn ghost sm" onClick={reloadAll}><RotateCw />Check again</button>}>
        <div className="cluster engine-summary">
          {caps ? <>
            <Chip tone="holo" icon={caps.torch_device === "cuda" || caps.torch_device === "mps" ? <Gpu /> : <Cpu />}>{deviceLabel(caps)}</Chip>
            <Chip tone={usable === engines.length ? "ok" : "default"} icon={<CircleCheck />}>{usable} of {engines.length} engines ready</Chip>
            {ready.data?.region && <Chip icon={<MapPin />}>Hosted in {ready.data.region}</Chip>}
          </> : loading ? <Skeleton width={260} height={28} radius={999} /> : null}
        </div>
        <ErrorBox error={ready.error} retry={ready.reload} />
        {modelsMissing && <div className="info-box small">One-click model downloads need a newer server. The engines below still show what is installed.</div>}
        {models.error && !modelsMissing && <ErrorBox error={models.error} retry={models.reload} />}
        {loading ? (
          <div className="engine-grid" aria-busy="true">
            {Array.from({ length: 4 }, (_, i) => <div key={i} className="card engine-card"><Skeleton height={40} width={40} radius={12} /><Skeleton height={14} /><Skeleton height={14} width="60%" /></div>)}
          </div>
        ) : (
          <>
            <h3 className="engine-group-title">3D reconstruction</h3>
            <div className="engine-grid">
              {engines.filter((e) => e.group === "reconstruction").map((e) => (
                <EngineCard key={e.id} engine={e} isAdmin={isAdmin} downloadsAvailable={!!models.data} onInstalled={reloadAll} />
              ))}
            </div>
            <h3 className="engine-group-title">People, privacy and depth</h3>
            <div className="engine-grid">
              {engines.filter((e) => e.group === "vision").map((e) => (
                <EngineCard key={e.id} engine={e} isAdmin={isAdmin} downloadsAvailable={!!models.data} onInstalled={reloadAll} />
              ))}
            </div>
          </>
        )}
        {flags.length > 0 && (
          <details className="engine-details">
            <summary>Details: raw capability flags</summary>
            <div className="scroll-x">
              <table className="t flags-table">
                <tbody>
                  {flags.map(([k, v]) => (
                    <tr key={k}>
                      <td className="mono">{k}</td>
                      <td><span className={`flag-value mono ${v === "true" ? "on" : v === "false" || v === "none" ? "off" : ""}`}>{v}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </Section>
    </div>
  );
}

function AiCard() {
  const ai = useAsync(() => systemApi.ai(), []);
  const models = Object.entries(ai.data?.models ?? {});
  return (
    <Section title={<><Bot />AI assistant</>} subtitle="Gemini helps with layout edits, floor plans and summaries. Numbers always come from the simulator.">
      <ErrorBox error={ai.error} retry={ai.reload} />
      {!ai.data && ai.loading ? (
        <div className="stack"><Skeleton width="60%" height={16} /><Skeleton height={12} /><Skeleton height={12} width="80%" /></div>
      ) : ai.data && (
        <>
          <div className={ai.data.configured ? "ok-box small" : "info-box small"}>
            {ai.data.configured
              ? <>Gemini is on{ai.data.tier ? <> · <b>{ai.data.tier}</b> tier</> : null}.</>
              : <>Gemini is off — the built-in rules engine handles layout edits and summaries.</>}
          </div>
          {models.length > 0 && (
            <dl className="ai-models">
              {models.map(([k, v]) => (
                <div key={k}><dt>{k.replace(/_/g, " ")}</dt><dd className="mono">{String(v)}</dd></div>
              ))}
            </dl>
          )}
          {(ai.data.policy ?? []).length > 0 && (
            <ul className="ai-policy">{ai.data.policy!.map((p) => <li key={p}>{p}</li>)}</ul>
          )}
        </>
      )}
    </Section>
  );
}

function TrainingCard() {
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    try {
      const data = await api.get<{ count: number }>("/training-samples", { limit: 20000 });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" }));
      a.download = "training-samples.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 30_000);
      toast.success(data.count ? `Downloaded ${data.count.toLocaleString()} corrections.` : "Downloaded — there are no corrections yet.");
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section title={<><Database />Training data</>} subtitle="Every correction a reviewer makes is kept as a training sample, so detection can be retrained on your spaces.">
      <div>
        <button type="button" className="btn" onClick={download} disabled={busy}>{busy ? <span className="spin" /> : <Download />}Download dataset (JSON)</button>
      </div>
    </Section>
  );
}

export function SystemTab() {
  return (
    <div className="stack">
      <EngineRoom />
      <div className="system-extra">
        <AiCard />
        <TrainingCard />
      </div>
    </div>
  );
}
