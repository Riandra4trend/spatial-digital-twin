import { ArrowRight, ChevronDown, Info } from "lucide-react";
import { Link } from "react-router-dom";

import type { LabStage } from "../api/lab";
import { Progress, Skeleton } from "../components/ui";
import { ArtifactGallery } from "./ArtifactGallery";
import { useLabView } from "./context";
import { duration, formatMetrics, STAGE_VERDICT, stageElapsed, stageInfo, stagePlaceholder, stageProgress } from "./model";

const PRIVACY = /^previews hidden/i;

/**
 * One pipeline stage: title, status / verdict / duration, the one-line summary; expanded, a plain-language
 * "what happens here", metric chips, notes and everything the stage produced. Pending stages explain what is
 * coming and cannot be expanded.
 */
export function StageCard({ stage, expanded, onToggle, progress, message, now }: {
  stage: LabStage; expanded: boolean; onToggle: () => void; progress: number; message: string | null; now: number;
}) {
  const { engineLink, lab } = useLabView();
  const info = stageInfo(stage.name);
  const title = stage.title || info?.title || stage.name;
  const chips = formatMetrics(stage);
  const verdict = stage.verdict && stage.status !== "failed" ? STAGE_VERDICT[stage.verdict] : null;
  const elapsed = stageElapsed(stage, now);
  // pending stages and skipped ones with nothing to show only explain themselves
  const interactive = stage.status !== "pending"
    && (stage.status !== "skipped" || stage.notes.length > 0 || stage.artifacts.length > 0 || Object.keys(stage.metrics).length > 0);
  const bodyId = `lab-body-${stage.name}`;
  const summary = stage.summary
    ?? (stage.status === "running" ? message || "Working on it…" : stagePlaceholder(stage, lab.stages));
  const local = stageProgress(stage.name, progress);

  const head = (
    <>
      <span className="lab-stage-line">
        <span className="lab-stage-title">{title}</span>
        <span className="lab-stage-badges">
          {stage.status === "running" && <span className="badge info pulse">Running</span>}
          {stage.status === "failed" && <span className="badge err">Stopped here</span>}
          {stage.status === "skipped" && <span className="badge">Skipped</span>}
          {stage.status === "pending" && <span className="badge">Up next</span>}
          {verdict && <span className={`badge ${verdict.tone === "default" ? "" : verdict.tone}`}>{verdict.label}</span>}
          {elapsed !== null && stage.status !== "pending" && stage.status !== "skipped" && (
            <span className="lab-dur mono" title="Time this step took">{duration(elapsed)}</span>
          )}
        </span>
      </span>
      {summary && <span className="lab-stage-summary">{summary}</span>}
    </>
  );

  return (
    <article className={`card lab-stage ${stage.status}${expanded && interactive ? " open" : ""}`} id={`stage-${stage.name}`}>
      <h3 className="lab-stage-h">
        {interactive ? (
          <button type="button" className="lab-stage-head" aria-expanded={expanded} aria-controls={bodyId} onClick={onToggle}>
            {head}
            <ChevronDown className="lab-chev" aria-hidden="true" />
          </button>
        ) : (
          <span className="lab-stage-head">{head}</span>
        )}
      </h3>
      {interactive && expanded && (
        <div className="lab-stage-body" id={bodyId}>
          {info && stage.status !== "skipped" && <p className="lab-what">{info.what}</p>}
          {stage.status === "running" && (
            <Progress value={local} shimmer label={`About ${Math.round(local * 100)}% of this step`} />
          )}
          {chips.length > 0 && (
            <ul className="lab-metrics" aria-label="Numbers from this step">
              {chips.map((c) => (
                <li key={c.key} className="lab-metric"><span>{c.label}</span><b className="mono">{c.value}</b></li>
              ))}
            </ul>
          )}
          {stage.notes.map((n) => (
            <div key={n} className="info-box lab-note">
              <Info className="box-icon" size={16} aria-hidden="true" />
              <span className="grow">{n}</span>
              {PRIVACY.test(n) && engineLink && <Link className="lab-note-link" to={engineLink}>Engine room<ArrowRight size={14} /></Link>}
            </div>
          ))}
          {stage.status === "running" ? (
            <div className="lab-running-art" aria-hidden="true">
              <Skeleton height={112} width={150} radius={14} />
              <Skeleton height={112} width={150} radius={14} />
              <Skeleton height={112} width={150} radius={14} />
              <span className="small muted">Previews appear when this step finishes.</span>
            </div>
          ) : (
            <ArtifactGallery stage={stage} />
          )}
        </div>
      )}
    </article>
  );
}
