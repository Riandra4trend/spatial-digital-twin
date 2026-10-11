import {
  Armchair, ChartScatter, Check, ClipboardCheck, DoorOpen, Focus, Inbox, Minus, Orbit, Package, Ruler, VenetianMask, X,
  type LucideIcon,
} from "lucide-react";
import type { CSSProperties } from "react";

import type { LabResponse, LabStage } from "../api/lab";
import { overallProgress, STAGE_STATUS_LABEL } from "./model";
import { StageCard } from "./StageCard";

/** One icon per stage, shown in the timeline node. */
export const STAGE_ICON: Record<string, LucideIcon> = {
  ingest: Inbox, keyframes: Focus, masking: VenetianMask, reconstruction: Orbit, fusion: ChartScatter, scale: Ruler,
  structure: DoorOpen, objects: Armchair, assets: Package, review: ClipboardCheck,
};

const BADGE: Partial<Record<LabStage["status"], LucideIcon>> = { done: Check, failed: X, skipped: Minus };

/**
 * The ten stages on a vertical rail: a round node per stage coloured by status (done: tick, running: spinning
 * holo ring, failed: red, skipped: dashed, pending: muted), each with its stage card.
 */
export function StageTimeline({ lab, now, isExpanded, onToggle }: {
  lab: LabResponse; now: number; isExpanded: (s: LabStage) => boolean; onToggle: (s: LabStage) => void;
}) {
  const progress = overallProgress(lab);
  const message = lab.job?.message ?? null;
  return (
    <ol className="lab-timeline" aria-label="Processing steps">
      {lab.stages.map((s, i) => {
        const Icon = STAGE_ICON[s.name] ?? Package;
        const Badge = BADGE[s.status];
        return (
          <li key={s.name} className={`lab-step ${s.status}`} style={{ "--i": i } as CSSProperties}>
            <div className="lab-rail">
              <span className="lab-node" title={STAGE_STATUS_LABEL[s.status]}>
                <Icon aria-hidden="true" />
                {Badge && <span className="lab-node-badge" aria-hidden="true"><Badge /></span>}
                <span className="visually-hidden">Step {i + 1}: {STAGE_STATUS_LABEL[s.status]}</span>
              </span>
            </div>
            <StageCard stage={s} expanded={isExpanded(s)} onToggle={() => onToggle(s)} progress={progress} message={message} now={now} />
          </li>
        );
      })}
    </ol>
  );
}
