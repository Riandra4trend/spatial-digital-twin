import {
  Box, Cctv, ChartNoAxesCombined, CloudDownload, Combine, FileImage, FileText, GitCompareArrows, RotateCw, ScanLine, Sparkles,
  WandSparkles, Workflow, type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";

import { jobsApi } from "../api/samples";
import type { Job } from "../api/types";
import { EmptyState, ErrorBox, IconButton, ProgressRing, Section, Segmented, StatusBadge } from "../components/ui";
import { fmtAgo, fmtDate, fmtDuration, parseApiDate } from "../lib/format";
import { useAsync, usePoll } from "../lib/hooks";
import { friendlyJobError, isJobFinished, usePageVisible } from "../samples/jobs";
import { SkeletonRows } from "./UsersTab";

const KINDS: Record<string, { label: string; icon: LucideIcon }> = {
  "scan.process": { label: "Scan processing", icon: ScanLine },
  "twin.splat": { label: "Photoreal splats", icon: Sparkles },
  "twin.change_detection": { label: "Change detection", icon: GitCompareArrows },
  "twin.stitch": { label: "Scan stitching", icon: Combine },
  "sim.run": { label: "Simulation", icon: ChartNoAxesCombined },
  "options.generate": { label: "Layout ideas", icon: WandSparkles },
  "floorplan.parse": { label: "Floor-plan import", icon: FileImage },
  "camera.autocalibrate": { label: "Camera auto-calibration", icon: Cctv },
  "samples.load": { label: "Sample load", icon: Box },
  "models.download": { label: "Model download", icon: CloudDownload },
  "report.render": { label: "Report", icon: FileText },
};

export function jobKind(kind: string): { label: string; icon: LucideIcon } {
  return KINDS[kind] ?? { label: kind.replace(/[._]/g, " "), icon: Workflow };
}

/** Run time of a job: start → finish, or start → now while it runs. */
export function jobDuration(job: Pick<Job, "started_at" | "finished_at">, now = Date.now()): number | null {
  const start = parseApiDate(job.started_at)?.getTime();
  if (start === undefined) return null;
  const end = parseApiDate(job.finished_at)?.getTime() ?? now;
  return Math.max(0, (end - start) / 1000);
}

type Filter = "all" | "active" | "failed";

export function JobsTab() {
  const visible = usePageVisible();
  const [filter, setFilter] = useState<Filter>("all");
  const jobs = useAsync(() => jobsApi.list({ limit: 100 }), []);
  const [checked, setChecked] = useState(() => Date.now());
  useEffect(() => {
    if (jobs.data) setChecked(Date.now());
  }, [jobs.data]);
  usePoll(() => jobs.reload(), 5000, visible);

  const all = jobs.data ?? [];
  const rows = all.filter((j) => (filter === "active" ? !isJobFinished(j.status) : filter === "failed" ? j.status === "failed" : true));
  const activeCount = all.filter((j) => !isJobFinished(j.status)).length;
  const failedCount = all.filter((j) => j.status === "failed").length;

  return (
    <Section solid title="Background jobs"
      subtitle={<>Scans, simulations, sample loads and model downloads. <span className="live-note"><span className={`jobs-live-dot${visible ? "" : " paused"}`} />{visible ? `Refreshing every 5 s · checked ${fmtAgo(checked)}` : "Paused while this tab is hidden"}</span></>}
      actions={<>
        <Segmented label="Show" value={filter} onChange={setFilter} options={[
          { id: "all", label: `All` },
          { id: "active", label: `Running${activeCount ? ` · ${activeCount}` : ""}` },
          { id: "failed", label: `Failed${failedCount ? ` · ${failedCount}` : ""}` },
        ]} />
        <IconButton icon={<RotateCw />} label="Refresh now" size="sm" onClick={jobs.reload} />
      </>}>
      <ErrorBox error={jobs.error} retry={jobs.reload} />
      {!jobs.data && jobs.loading ? <SkeletonRows rows={5} cols={5} /> : jobs.data && !rows.length ? (
        <EmptyState art="orbi" title={filter === "all" ? "No jobs yet" : filter === "active" ? "Nothing running" : "No failed jobs"}>
          {filter === "all" ? "Scans, simulations and downloads appear here while they run." : filter === "active" ? "All quiet — every job has finished." : "Everything that ran finished cleanly."}
        </EmptyState>
      ) : jobs.data && (
        <div className="scroll-x stack-wrap">
          <table className="t admin-table jobs-table stack-sm">
            <thead><tr><th>Job</th><th>Status</th><th>Progress</th><th>Started</th><th className="num">Took</th></tr></thead>
            <tbody>
              {rows.map((j) => {
                const { label, icon: Icon } = jobKind(j.kind);
                const running = j.status === "running";
                const err = friendlyJobError(j.error);
                return (
                  <tr key={j.id}>
                    <td className="full">
                      <div className="job-kind">
                        <span className="job-icon" aria-hidden="true"><Icon /></span>
                        <div className="person-text">
                          <b>{label}</b>
                          <span className="mono">{j.kind} · {j.id.slice(0, 8)}</span>
                        </div>
                      </div>
                    </td>
                    <td data-label="Status"><StatusBadge status={j.status} /></td>
                    <td className="job-progress full" data-label="Progress">
                      {running ? (
                        <div className="row">
                          <ProgressRing value={j.progress} size={30} stroke={4} tone="holo" />
                          <span className="small">{Math.round(j.progress * 100)} %{j.stage ? ` · ${j.stage}` : ""}</span>
                        </div>
                      ) : err ? (
                        <span className="small text-err job-error" title={j.error ?? undefined}>{err}</span>
                      ) : (
                        <span className="small muted">{j.message || j.stage || (j.status === "queued" ? "Waiting for a worker" : "–")}</span>
                      )}
                    </td>
                    <td className="small muted nowrap" data-label="Started" title={fmtDate(j.created_at)}>{fmtAgo(j.started_at ?? j.created_at)}</td>
                    <td className="num small" data-label="Took">{fmtDuration(jobDuration(j))}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}
