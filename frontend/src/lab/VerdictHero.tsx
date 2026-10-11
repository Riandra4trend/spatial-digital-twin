import {
  Box, Camera, CircleAlert, CircleCheck, CircleX, Download, Info, PartyPopper, RotateCw, Sparkles, TriangleAlert, Trophy,
  Wifi, X, type LucideIcon,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import type { LabResponse, LabStage } from "../api/lab";
import { Orbi } from "../components/brand";
import { Confirm, ProgressRing } from "../components/ui";
import {
  classifyReasons, duration, failureHeadline, groundTruth, isActive, overallProgress, runSeconds, STAGE_STATUS_LABEL, stepOf,
  waitingHeadline, type Tone,
} from "./model";

const REASON_ICON: Record<Tone, LucideIcon> = { ok: CircleCheck, warn: TriangleAlert, err: CircleX, info: Info, holo: Info, default: Info };

export interface HeroActions {
  /** May cancel / re-run the scan (scan:upload). */
  canUpload: boolean;
  /** Capture hub of the scan's space (for "Try again with tips"). */
  captureHref: string | null;
  onCancel: () => Promise<void>;
  onRetry: () => Promise<void>;
  onDownload: () => void;
}

/** Ten dots, one per stage, coloured by status: how far the run got at a glance. */
function MiniRail({ stages }: { stages: LabStage[] }) {
  const done = stages.filter((s) => s.status === "done").length;
  const failed = stages.some((s) => s.status === "failed");
  const text = done === stages.length ? `All ${stages.length} steps done`
    : failed ? `Got through ${done} of ${stages.length} steps` : `${done} of ${stages.length} steps done`;
  return (
    <div className="lab-minirail">
      <span className="lab-minirail-dots" aria-hidden="true">
        {stages.map((s) => <span key={s.name} className={`lab-mini ${s.status}`} title={`${s.title}: ${STAGE_STATUS_LABEL[s.status]}`} />)}
      </span>
      <span className="small muted">{text}</span>
    </div>
  );
}

const WAIT_KICKER: Record<string, string> = { uploading: "Uploading", queued: "Queued", cancelling: "Stopping", processing: "Processing" };

function WorkingHero({ lab, now, stale, actions }: { lab: LabResponse; now: number; stale: boolean; actions: HeroActions }) {
  const [confirm, setConfirm] = useState(false);
  const progress = overallProgress(lab);
  const step = stepOf(lab);
  const secs = runSeconds(lab, now);
  const status = lab.scan.status;
  const sub = [step ? `Step ${step.index} of ${step.total}` : null, secs !== null && status === "processing" ? `running for ${duration(secs)}` : null]
    .filter(Boolean).join(" · ");
  const cancellable = actions.canUpload && (status === "queued" || status === "processing" || status === "uploading");
  return (
    <section className="card hero lab-hero working" aria-labelledby="lab-hero-title">
      <div className="lab-hero-art"><Orbi mood="thinking" size={108} /></div>
      <div className="lab-hero-main" aria-live="polite">
        <div className="lab-kickers">
          <span className="chip holo lab-kicker"><span className="lab-live-dot" aria-hidden="true" />{WAIT_KICKER[status] ?? "Working"}</span>
          {stale && <span className="chip warn"><Wifi aria-hidden="true" />Reconnecting…</span>}
        </div>
        <h2 id="lab-hero-title" className="lab-headline">{waitingHeadline(lab)}</h2>
        {sub && <p className="lab-hero-sub">{sub}</p>}
        {lab.job?.message && <p className="lab-job mono">{lab.job.message}</p>}
        {status === "processing" && <MiniRail stages={lab.stages} />}
        <p className="small muted lab-hero-note">You can leave this page: processing carries on, and every step will be here when you come back.</p>
        {cancellable && (
          <div className="lab-hero-actions">
            <button type="button" className="btn ghost sm" onClick={() => setConfirm(true)}><X />Cancel processing</button>
          </div>
        )}
      </div>
      <div className="lab-hero-side">
        <ProgressRing value={status === "queued" || status === "uploading" ? null : progress} size={104} stroke={9} tone="holo" />
        <span className="small muted">overall</span>
      </div>
      {confirm && (
        <Confirm title="Cancel processing?" danger confirmLabel="Cancel processing"
          text="The steps finished so far stay visible here. You can process the capture again later."
          onConfirm={actions.onCancel} onClose={() => setConfirm(false)} />
      )}
    </section>
  );
}

const KICKER: Record<string, { text: string; icon: LucideIcon; tone: string }> = {
  works: { text: "Twin ready", icon: PartyPopper, tone: "ok" },
  partial: { text: "Twin ready · needs a check", icon: Sparkles, tone: "warn" },
  failed: { text: "No twin this time", icon: CircleAlert, tone: "err" },
};

function VerdictCard({ lab, stale, actions }: { lab: LabResponse; stale: boolean; actions: HeroActions }) {
  const v = lab.verdict!;
  const gt = groundTruth(lab);
  const reasons = classifyReasons(v, lab.stages, !!gt);
  const kicker = KICKER[v.level] ?? KICKER.failed;
  const KickerIcon = kicker.icon;
  const failed = v.level === "failed";
  const retryable = actions.canUpload && failed && (lab.scan.status === "failed" || lab.scan.status === "cancelled") && !lab.scan.data_deleted_at;
  const [busy, setBusy] = useState(false);
  const retry = async () => {
    setBusy(true);
    try {
      await actions.onRetry();
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className={`card hero lab-hero verdict ${v.level}`} aria-labelledby="lab-hero-title">
      <div className="lab-hero-art">
        <Orbi mood={v.level === "works" ? "happy" : v.level === "partial" ? "curious" : "sad"} size={116} />
        {!failed && (
          <div className="lab-score" title="Quality score: 75 or more is good">
            <ProgressRing value={v.score / 100} size={64} stroke={6} tone={v.level === "works" ? "ok" : "sunset"}>
              <b className="mono">{v.score}</b>
            </ProgressRing>
            <span className="small muted">quality<br />score</span>
          </div>
        )}
      </div>
      <div className="lab-hero-main">
        <div className="lab-kickers">
          <span className={`chip ${kicker.tone} lab-kicker`}><KickerIcon aria-hidden="true" />{kicker.text}</span>
          {stale && <span className="chip warn"><Wifi aria-hidden="true" />Reconnecting…</span>}
        </div>
        <h2 id="lab-hero-title" className="lab-headline">{failed ? failureHeadline(v.headline) : v.headline}</h2>
        {gt && (
          <div className="lab-gt">
            <span className="lab-gt-icon" aria-hidden="true"><Trophy /></span>
            <span><b>{gt.headline}</b>{gt.detail && <span className="small">{gt.detail}</span>}</span>
          </div>
        )}
        {reasons.length > 0 && (
          <ul className="lab-reasons" aria-label="Why">
            {reasons.map((r) => {
              const Icon = REASON_ICON[r.tone];
              return <li key={r.text} className={r.tone}><Icon aria-hidden="true" /><span>{r.text}</span></li>;
            })}
          </ul>
        )}
        <MiniRail stages={lab.stages} />
      </div>
      <div className="lab-hero-next">
        {v.next_steps.length > 0 && (
          <>
            <h3>{failed ? "How to make it work" : "Next steps"}</h3>
            <ol className="lab-next">
              {v.next_steps.map((s, i) => <li key={s}><span className="lab-next-n" aria-hidden="true">{i + 1}</span><span>{s}</span></li>)}
            </ol>
          </>
        )}
        <div className="lab-hero-actions">
          {!failed && lab.twin_id && (
            <Link className="btn primary" to={`/twins/${lab.twin_id}/review`}><Box />Review the twin</Link>
          )}
          {failed && actions.captureHref && actions.canUpload && (
            <Link className="btn primary" to={actions.captureHref}><Camera />Try again with tips</Link>
          )}
          {retryable && (
            <button type="button" className="btn" onClick={retry} disabled={busy}>{busy ? <span className="spin" /> : <RotateCw />}Process again</button>
          )}
          <button type="button" className="btn ghost" onClick={actions.onDownload}><Download />Download report (JSON)</button>
        </div>
      </div>
    </section>
  );
}

function NoRecordHero({ lab, fallback, actions }: { lab: LabResponse; fallback: boolean; actions: HeroActions }) {
  const retryable = actions.canUpload && (lab.scan.status === "failed" || lab.scan.status === "cancelled") && !lab.scan.data_deleted_at;
  return (
    <section className="card hero lab-hero empty" aria-labelledby="lab-hero-title">
      <div className="lab-hero-art"><Orbi mood="idle" size={104} /></div>
      <div className="lab-hero-main">
        <h2 id="lab-hero-title" className="lab-headline">No step-by-step record for this capture</h2>
        <p className="muted">
          {fallback
            ? "This server does not have the Pipeline Lab yet, so only the overall progress can be shown."
            : "It was processed before the Pipeline Lab existed."}
          {" "}{retryable ? "Process it again to watch every step." : actions.captureHref && actions.canUpload ? "Capture the room again to watch every step." : ""}
        </p>
        <div className="lab-hero-actions">
          {retryable && <button type="button" className="btn primary" onClick={() => actions.onRetry()}><RotateCw />Process again</button>}
          {!retryable && actions.captureHref && actions.canUpload && <Link className="btn" to={actions.captureHref}><Camera />Open the capture hub</Link>}
          {lab.twin_id && <Link className="btn" to={`/twins/${lab.twin_id}/review`}><Box />Review the twin</Link>}
        </div>
      </div>
    </section>
  );
}

/**
 * The top of the Lab: while processing, Orbi thinking with the overall progress and the current stage; when done,
 * the honest verdict (Orbi happy / curious / sad, headline, reasons, ground truth for real samples, numbered next
 * steps, the main action and the JSON report).
 */
export function VerdictHero({ lab, now, stale, fallback, actions }: {
  lab: LabResponse; now: number; stale: boolean; fallback: boolean; actions: HeroActions;
}) {
  if (isActive(lab)) return <WorkingHero lab={lab} now={now} stale={stale} actions={actions} />;
  if (lab.verdict) return <VerdictCard lab={lab} stale={stale} actions={actions} />;
  return <NoRecordHero lab={lab} fallback={fallback} actions={actions} />;
}
