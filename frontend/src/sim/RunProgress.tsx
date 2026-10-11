import { X } from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { SimulationRun } from "../api/types";
import { Orbi } from "../components/brand";
import { Progress } from "../components/ui";
import { plural } from "../lib/format";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";

/** A queued or running simulation: Orbi thinking, progress with shimmer, and a cancel button for those allowed. */
export function RunProgress({ run, what = "Simulating", onCancelled }: { run: SimulationRun; what?: string; onCancelled?: () => void }) {
  const canRun = useAuth((s) => s.can("sim:run"));
  const [stopping, setStopping] = useState(false);
  const queued = run.status === "queued" && !run.progress;
  const pct = Math.round((run.progress || 0) * 100);
  const cancel = async () => {
    setStopping(true);
    try {
      await api.post(`/runs/${run.id}/cancel`);
      toast.info("Stopping the simulation…");
      onCancelled?.();
    } catch (e) {
      toast.error(e);
      setStopping(false);
    }
  };
  return (
    <section className="card run-progress" aria-live="polite">
      <Orbi mood="thinking" size={76} />
      <div className="run-progress-main">
        <h3>{queued ? "Waiting for a free worker…" : `${what}…`}</h3>
        <p className="small muted">{plural(run.seeds, "run")} with different random arrivals, so the results come as honest ranges. Usually done within a minute.</p>
        <Progress value={queued ? 0.02 : run.progress} shimmer label={queued ? "Queued" : `${pct} %`} />
      </div>
      {canRun && (
        <button type="button" className="btn ghost sm" onClick={cancel} disabled={stopping}><X />{stopping ? "Stopping" : "Cancel"}</button>
      )}
    </section>
  );
}
