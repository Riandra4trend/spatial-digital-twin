import { CircleCheck, Pause, Play, RotateCw, ShieldCheck, SlidersHorizontal } from "lucide-react";
import type { ReactNode, RefObject } from "react";

import { errorHint } from "../api/client";
import { Chip, Field, Progress, ProgressRing, errorText } from "../components/ui";
import { fmtBytes, fmtDuration } from "../lib/format";
import type { HintInput } from "./hints";
import type { UploadState } from "./useUploadFlow";

/** "The space owner agreed…" consent, required before every capture upload. */
export function ConsentCheck({ checked, onChange, disabled }: { checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <label className="consent">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="consent-text">
        <b>The space owner agreed to this capture.</b>
        <span className="muted"><ShieldCheck aria-hidden="true" />People are hidden and faces blurred before anything is stored.</span>
      </span>
    </label>
  );
}

/** Optional camera details that help the reconstruction find real-world scale. */
export function AdvancedHints({ value, onChange, errors, disabled, fov = true }: {
  value: HintInput; onChange: (v: HintInput) => void; errors: Partial<Record<keyof HintInput, string>>; disabled?: boolean; fov?: boolean;
}) {
  const open = !!(value.height || value.fov);
  return (
    <details className="cap-advanced" open={open || undefined}>
      <summary><SlidersHorizontal aria-hidden="true" />Camera details <span className="muted">(optional)</span></summary>
      <div className="cap-advanced-grid">
        <Field label="Camera height (m)" hint={errors.height ? <span className="text-err">{errors.height}</span> : "How high you held the camera. Helps real-world scale."}>
          <input inputMode="decimal" placeholder="e.g. 1.4" value={value.height} disabled={disabled} aria-invalid={!!errors.height || undefined}
            onChange={(e) => onChange({ ...value, height: e.target.value })} />
        </Field>
        {fov && (
          <Field label="Field of view (°)" hint={errors.fov ? <span className="text-err">{errors.fov}</span> : "Across the long side. Leave empty if unsure (phones ≈ 65–70°)."}>
            <input inputMode="decimal" placeholder="e.g. 66" value={value.fov} disabled={disabled} aria-invalid={!!errors.fov || undefined}
              onChange={(e) => onChange({ ...value, fov: e.target.value })} />
          </Field>
        )}
      </div>
    </details>
  );
}

const nounFor = (p: UploadState["progress"], noun: { one: string; many: string }) =>
  p && p.filesTotal > 1 ? `${p.filesDone} of ${p.filesTotal} ${noun.many}` : noun.one;

/**
 * Upload progress card: ring and bar, bytes, speed and time left, and Pause / Resume / Try again. `anchor` marks the
 * element the success confetti bursts from.
 */
export function UploadStatus({ state, noun, onPause, onResume, anchor, extra }: {
  state: UploadState; noun: { one: string; many: string }; onPause: () => void; onResume: () => void;
  anchor?: RefObject<HTMLDivElement | null>; extra?: ReactNode;
}) {
  if (state.phase === "idle") return null;
  const p = state.progress;
  const frac = p && p.total ? p.sent / p.total : 0;
  const waiting = state.phase === "uploading" && (!p || p.phase === "creating" || p.phase === "verifying");
  const title = state.phase === "done" ? "Uploaded!"
    : state.phase === "paused" ? "Upload paused"
      : state.phase === "error" ? "Upload stopped"
        : !p || p.phase === "creating" ? "Getting ready…"
          : p.phase === "verifying" ? "Checking your files…"
            : `Uploading ${nounFor(p, noun)}`;
  const facts = [p ? `${fmtBytes(p.sent)} of ${fmtBytes(p.total)}` : null];
  if (state.phase === "uploading" && state.rate) facts.push(`${fmtBytes(state.rate)}/s`);
  if (state.phase === "uploading" && state.eta !== null && state.eta > 1) facts.push(`about ${fmtDuration(state.eta)} left`);
  const hint = state.phase === "error" ? errorHint(state.error) : null;
  return (
    <div ref={anchor} className={`upload-card ${state.phase}`} role="status" aria-live="polite">
      <ProgressRing value={waiting ? null : state.phase === "done" ? 1 : frac} size={64} stroke={6} tone={state.phase === "done" ? "ok" : waiting ? "holo" : "sunset"}>
        {state.phase === "done" ? <CircleCheck aria-hidden="true" /> : undefined}
      </ProgressRing>
      <div className="upload-card-body">
        <div className="upload-card-title">
          <b>{title}</b>
          {p?.resumed && state.phase === "uploading" && <Chip tone="holo">Resumed</Chip>}
        </div>
        {state.phase === "error" ? (
          <div className="upload-card-error">
            <span className="text-err">{errorText(state.error)}</span>
            {hint && <span className="small muted">{hint}</span>}
          </div>
        ) : state.phase === "paused" ? (
          <span className="small muted">Paused at {Math.round(frac * 100)}%. It continues where it stopped — even after a reload, if you pick the same files.</span>
        ) : state.phase === "done" ? (
          <span className="small muted">Opening the Pipeline Lab, where you can watch every step…</span>
        ) : (
          <span className="small muted mono-facts">{facts.filter(Boolean).join(" · ")}</span>
        )}
        {state.phase !== "done" && state.phase !== "error" && <Progress value={frac} shimmer={state.phase === "uploading"} />}
        {extra}
      </div>
      <div className="upload-card-actions">
        {state.phase === "uploading" && <button type="button" className="btn sm" onClick={onPause} disabled={waiting && p?.phase === "verifying"}><Pause />Pause</button>}
        {state.phase === "paused" && <button type="button" className="btn sm primary" onClick={onResume}><Play />Resume</button>}
        {state.phase === "error" && <button type="button" className="btn sm" onClick={onResume}><RotateCw />Try again</button>}
      </div>
    </div>
  );
}

/** A numbered tip with an icon (capture coaching lists). */
export function Tip({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <li className="cap-tip">
      <span className="cap-tip-icon" aria-hidden="true">{icon}</span>
      <span><b>{title}</b><span className="muted">{children}</span></span>
    </li>
  );
}
