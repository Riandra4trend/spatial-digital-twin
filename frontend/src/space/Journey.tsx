import { ArrowRight, Cctv, ChartNoAxesCombined, Check, LayoutPanelTop, Lightbulb, ScanLine, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";

import type { SpaceSummary } from "../api/types";
import { ProgressRing, Skeleton } from "../components/ui";
import { journeySteps, type JourneyId } from "./overview";

const ICON: Record<JourneyId, LucideIcon> = { capture: ScanLine, plan: LayoutPanelTop, live: Cctv, simulate: ChartNoAxesCombined };

/** A playful nudge for the next step (or, when everything is done, for getting more out of it). */
const TIP: Record<JourneyId | "done", string> = {
  capture: "20–60 overlapping photos taken while walking around the room are the quickest way in.",
  plan: "Auto-generate proposes three layouts that keep doors, exits and wheelchair routes clear.",
  live: "No CCTV handy? A phone or a looping video file works as a camera too.",
  simulate: "Simulate a busy hour to see where queues build up before you move a single table.",
  done: "Compare options side by side, then share a private link with your client.",
};

/** "Your space journey": four steps from capture to simulation, each with its status and a link. */
export function Journey({ spaceId, summary, hasTwin, onPlan }: {
  spaceId: string; summary: SpaceSummary | null; hasTwin: boolean; onPlan?: () => void;
}) {
  const steps = journeySteps(summary, hasTwin);
  const done = steps.filter((s) => s.done).length;
  const next = steps.find((s) => !s.done)?.id;
  const to: Record<JourneyId, string> = {
    capture: `/spaces/${spaceId}/capture`, plan: "#options", live: `/spaces/${spaceId}/cameras`, simulate: `/spaces/${spaceId}/simulation`,
  };
  return (
    <section className="card journey" aria-labelledby="journey-title">
      <div className="journey-head">
        <div>
          <h2 id="journey-title">Your space journey</h2>
          <p className="section-sub">{done === 4 ? "Everything is set up. Nice work!" : `${done} of 4 done — keep going!`}</p>
        </div>
        <ProgressRing value={summary ? done / 4 : null} size={48} stroke={5} tone={done === 4 ? "ok" : "sunset"}>
          {summary ? <span>{done}/4</span> : undefined}
        </ProgressRing>
      </div>
      <ol className="journey-steps">
        {steps.map((s) => {
          const Icon = ICON[s.id];
          const body = (
            <>
              <span className={`journey-icon${s.done ? " done" : s.id === next ? " next" : ""}`} aria-hidden="true">{s.done ? <Check /> : <Icon />}</span>
              <span className="journey-text">
                <b>{s.title}{s.id === next && <span className="journey-next">Next up</span>}</b>
                <span>{summary || s.id === "capture" ? s.status : <Skeleton width={120} height={12} />}</span>
              </span>
              <span className="journey-cta">{s.cta}<ArrowRight aria-hidden="true" /></span>
            </>
          );
          return (
            <li key={s.id} className={s.done ? "done" : undefined}>
              {s.id === "plan" ? (
                <a href={to.plan} className="journey-link" onClick={(e) => {
                  if (!onPlan) return;
                  e.preventDefault();
                  onPlan();
                }}>{body}</a>
              ) : (
                <Link to={to[s.id]} className="journey-link">{body}</Link>
              )}
            </li>
          );
        })}
      </ol>
      {summary && (
        <p className="journey-tip"><Lightbulb aria-hidden="true" />{TIP[next ?? "done"]}</p>
      )}
    </section>
  );
}
