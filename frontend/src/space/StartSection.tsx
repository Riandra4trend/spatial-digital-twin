import { ArrowRight, Sparkles } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api } from "../api/client";
import type { Option, Scan, Space, Twin } from "../api/types";
import { CAPTURE_METHODS } from "../capture/methods";
import { Orbi } from "../components/brand";
import { ProgressRing } from "../components/ui";
import { SPACE_TYPE_LABEL } from "../lib/format";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { captureState, captureTitle } from "./captures";
import "../capture/tones.css";

const DEMO_LAYOUT: Record<string, string> = { cafe: "cafe", restaurant: "cafe", event: "event", retail: "retail", warehouse: "warehouse", office: "office" };
const START_METHODS = CAPTURE_METHODS.filter((m) => ["photos", "video", "record", "app"].includes(m.id));

/**
 * No twin yet: capture first (the hub's methods and real samples), with drawing from scratch, a sample layout and a
 * floor-plan import as the secondary ways in.
 */
export function StartSection({ space, onCreated, activeScan }: { space: Space; onCreated: () => void; activeScan?: Scan | null }) {
  const can = useAuth((s) => s.can);
  const nav = useNavigate();
  const [busy, setBusy] = useState(false);
  const demo = DEMO_LAYOUT[space.type];
  const create = async (fromDemo?: string) => {
    setBusy(true);
    try {
      const t = await api.post<Twin>(`/spaces/${space.id}/twins`, fromDemo ? { from_demo: fromDemo } : {});
      onCreated();
      const opts = await api.get<Option[]>(`/twins/${t.id}/options`);
      if (opts[0]) nav(`/options/${opts[0].id}`);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  const capture = can("scan:upload");
  const draw = can("option:edit");
  return (
    <section className="card hero start-hero">
      <div className="start-head">
        <Orbi mood={activeScan ? "thinking" : "wave"} size={96} className="start-orbi" />
        <div>
          <h2>{activeScan ? "Your twin is on its way" : "Let's build your twin"}</h2>
          <p className="muted">
            {activeScan
              ? "We're turning your capture into a 3D twin. Watch every step in the Pipeline Lab — or add another capture meanwhile."
              : capture
                ? "Capture the room with a few photos, a video or your phone — we turn it into a 3D twin you can plan and bring to life."
                : "This space has no twin yet. Ask a manager, planner or technician to capture it."}
          </p>
        </div>
      </div>
      {activeScan && (
        <Link to={`/scans/${activeScan.id}`} className="start-progress">
          <ProgressRing value={activeScan.status === "processing" ? activeScan.progress : null} size={48} stroke={5} tone="holo" />
          <span className="start-progress-text">
            <b>{captureTitle(activeScan)}</b>
            <span>{captureState(activeScan).detail}</span>
          </span>
          <span className="start-progress-go">Watch it in the Lab<ArrowRight aria-hidden="true" /></span>
        </Link>
      )}
      {capture && (
        <div className="start-methods stagger">
          {START_METHODS.map((m, i) => {
            const Icon = m.icon;
            return (
              <Link key={m.id} to={`/spaces/${space.id}/capture?method=${m.id}`} className={`start-method cap-tone-${m.tone}`} style={{ ["--i" as string]: i }}>
                <span className="start-method-icon" aria-hidden="true"><Icon /></span>
                <span className="start-method-text"><b>{m.title}</b><span>{m.best}</span></span>
                <ArrowRight className="start-method-go" aria-hidden="true" />
              </Link>
            );
          })}
        </div>
      )}
      <div className="start-foot">
        <Link className="btn holo" to="/samples"><Sparkles />Try real sample data</Link>
        {draw && (
          <span className="small muted start-alt">
            Prefer drawing?{" "}
            <button type="button" className="link-btn" disabled={busy} onClick={() => void create()}>Draw from scratch</button>
            {demo && <> · <button type="button" className="link-btn" disabled={busy} onClick={() => void create(demo)}>start from a sample {SPACE_TYPE_LABEL[space.type]?.toLowerCase()} layout</button></>}
            {" "}· <a href="#floorplans">import a floor plan</a>
            {busy && <span className="spin" />}
          </span>
        )}
      </div>
    </section>
  );
}
