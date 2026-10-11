import { ExternalLink, Scale, Timer } from "lucide-react";

import type { LabResponse } from "../api/lab";
import { iconFor, SCAN_KIND_ICON } from "../components/icons";
import { Chip } from "../components/ui";
import { fmtNum } from "../lib/format";
import { captureTitle, duration, inputLine, isActive, runSeconds, sampleInfo, shortDuration, timeBreakdown } from "./model";
import { STAGE_ICON } from "./StageTimeline";

function deviceName(device: unknown): string | null {
  if (typeof device === "string") return device || null;
  if (device && typeof device === "object") {
    const d = device as Record<string, unknown>;
    const model = typeof d.model === "string" ? d.model : null;
    const os = typeof d.os === "string" && d.os !== "n/a" ? d.os : null;
    return [model, os].filter(Boolean).join(" · ") || null;
  }
  return null;
}

/** Side rail: what was captured (and where real sample data comes from) and where the processing time went. */
export function RunOverview({ lab, now, onJump }: { lab: LabResponse; now: number; onJump: (stage: string) => void }) {
  const KindIcon = iconFor(SCAN_KIND_ICON, lab.input.kind);
  const line = inputLine(lab.input);
  const sample = sampleInfo(lab.input);
  const device = deviceName(lab.input.device);
  const hints = lab.input.capture_hints;
  const rows = timeBreakdown(lab, now);
  const total = runSeconds(lab, now);
  const max = Math.max(...rows.map((r) => r.seconds), 1);
  return (
    <div className="lab-aside-inner">
      <section className="card solid lab-side">
        <h2 className="lab-side-title"><KindIcon aria-hidden="true" />What went in</h2>
        <div className="lab-input">
          <b>{captureTitle(lab.input, lab.scan.kind)}</b>
          {line && <span className="small muted mono">{line}</span>}
          {device && <span className="small muted">{device}</span>}
          {hints && (typeof hints.hfov_deg === "number" || typeof hints.camera_height_m === "number") && (
            <span className="small muted">
              {[typeof hints.hfov_deg === "number" ? `${fmtNum(hints.hfov_deg, 0)}° field of view` : null,
                typeof hints.camera_height_m === "number" ? `camera at ${fmtNum(hints.camera_height_m, 2)} m` : null].filter(Boolean).join(" · ")}
            </span>
          )}
        </div>
        {sample && (
          <div className="lab-sample">
            <div className="row wrap">
              <Chip tone="holo">Real sample data</Chip>
              {sample.licence && <Chip icon={<Scale />}>{sample.licence}</Chip>}
            </div>
            <b className="small">{sample.title}</b>
            {sample.attribution && <span className="small muted">{sample.attribution}</span>}
            {sample.url && (
              <a className="small lab-sample-link" href={sample.url} target="_blank" rel="noreferrer">
                Where it comes from<ExternalLink size={13} aria-hidden="true" />
              </a>
            )}
          </div>
        )}
      </section>
      {rows.length > 0 && (
        <section className="card solid lab-side">
          <h2 className="lab-side-title"><Timer aria-hidden="true" />Where the time went</h2>
          <ul className="lab-time">
            {rows.map((r) => {
              const Icon = STAGE_ICON[r.name];
              return (
                <li key={r.name}>
                  <button type="button" className={`lab-time-row ${r.status}`} onClick={() => onJump(r.name)} title={`Go to “${r.title}”`}>
                    <span className="lab-time-name">{Icon && <Icon aria-hidden="true" />}<span className="truncate">{r.short}</span></span>
                    <span className="lab-time-bar" aria-hidden="true"><span style={{ width: `${Math.max(2, (r.seconds / max) * 100)}%` }} /></span>
                    <span className="lab-time-s mono" title={duration(r.seconds)}>{shortDuration(r.seconds)}</span>
                  </button>
                </li>
              );
            })}
          </ul>
          {total !== null && (
            <div className="lab-time-total"><span>{isActive(lab) ? "So far" : "Total"}</span><b className="mono">{duration(total)}</b></div>
          )}
        </section>
      )}
    </div>
  );
}
