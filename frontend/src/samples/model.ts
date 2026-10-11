import type { SampleInfo } from "../api/samples";
import type { Job } from "../api/types";
import { friendlyJobError, jobProgressText } from "./jobs";

/** The sample to try first: the real RGB-D office scan (SPEC_DESIGN §8). */
export const RECOMMENDED_SAMPLE = "tum-office-rgbd";

/** Samples that become a scan (and so have a Pipeline Lab page); the others become camera feeds. */
export const SCAN_KINDS = new Set(["rgbd_scan", "video", "photos"]);

export const isScanSample = (s: Pick<SampleInfo, "kind">) => SCAN_KINDS.has(s.kind);

/** The server marks the sample to try first; older servers do not, so fall back to the RGB-D office scan. */
export const isRecommended = (s: Pick<SampleInfo, "id" | "recommended">) => s.recommended ?? s.id === RECOMMENDED_SAMPLE;

/** Recommended first, then scans (in server order), then camera clips (in server order). */
export function orderSamples<T extends Pick<SampleInfo, "id" | "kind" | "recommended">>(samples: readonly T[]): T[] {
  const rank = (s: T) => (isRecommended(s) ? 0 : isScanSample(s) ? 1 : 2);
  return samples.map((s, i) => ({ s, i })).sort((a, b) => rank(a.s) - rank(b.s) || a.i - b.i).map(({ s }) => s);
}

/** Download size for a chip: "No download", "<1 MB", "14 MB", "782 MB", "1.2 GB". */
export function fmtSizeMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined || !Number.isFinite(mb) || mb <= 0) return "No download";
  if (mb < 1) return "<1 MB";
  if (mb < 1000) return `${Math.round(mb)} MB`;
  return `${(mb / 1000).toFixed(1)} GB`;
}

/** "CC-BY-4.0" → "CC BY 4.0"; "Apache-2.0" stays. */
export function fmtLicence(licence: string | null | undefined): string {
  if (!licence) return "Licence unknown";
  return /^CC-/i.test(licence) ? licence.replace(/-/g, " ").replace(/^cc/i, "CC") : licence;
}

export type SamplePhase = "idle" | "fetched" | "loading" | "loaded" | "failed";

export interface SampleState {
  phase: SamplePhase;
  /** 0–1, or null while waiting (indeterminate). */
  progress: number | null;
  /** Running job line ("Downloading 312 of 782 MB"). */
  message: string | null;
  error: string | null;
  spaceId: string | null;
  scanId: string | null;
}

const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

/**
 * What a sample card shows, from the list entry plus the job being watched (which is fresher than the list):
 * a running job means loading, a finished one decides loaded / failed until the list catches up.
 */
export function sampleState(sample: SampleInfo, job?: Job | null): SampleState {
  const base: SampleState = { phase: "idle", progress: null, message: null, error: null, spaceId: sample.space_id, scanId: sample.scan_id };
  if (job) {
    if (job.status === "queued" || job.status === "running") {
      return { ...base, phase: "loading", progress: job.status === "queued" ? null : job.progress ?? null, message: jobProgressText(job) };
    }
    if (job.status === "done") {
      const r = job.result ?? {};
      return { ...base, phase: "loaded", spaceId: str(r.space_id) ?? sample.space_id, scanId: str(r.scan_id) ?? sample.scan_id };
    }
    if (job.status === "failed") return { ...base, phase: "failed", error: friendlyJobError(job.error) ?? "Loading stopped with an error." };
    // cancelled: fall through to whatever the list says (unless it still thinks the job runs)
    if (sample.status === "loading") return { ...base, phase: sample.space_id ? "loaded" : "idle" };
  }
  switch (sample.status) {
    case "fetched":
      return { ...base, phase: "fetched" };
    case "loading":
      return { ...base, phase: "loading", progress: sample.progress ?? null, message: jobProgressText({ status: "running", stage: sample.stage ?? null, message: sample.message ?? null }) };
    case "loaded":
      return { ...base, phase: "loaded" };
    case "failed":
      return { ...base, phase: "failed", error: friendlyJobError(sample.error) ?? "The last load did not finish." };
    default:
      return base;
  }
}

/** Status badge for a phase: [StatusBadge status, label]. */
export function phaseBadge(phase: SamplePhase): [string, string] {
  switch (phase) {
    case "fetched":
      return ["fetched", "Downloaded"];
    case "loading":
      return ["loading", "Loading"];
    case "loaded":
      return ["loaded", "Loaded"];
    case "failed":
      return ["failed", "Failed"];
    default:
      return ["not_fetched", "Not downloaded"];
  }
}

/** Plain-language state of the scan a sample created (Lab progress / verdict). */
export interface ScanProgress {
  tone: "busy" | "ok" | "warn" | "err" | "muted";
  label: string;
  progress: number | null;
}

export function scanProgress(scan: { status: string; progress: number | null; lab_verdict?: { level?: string | null; score?: number | null } | null } | null | undefined): ScanProgress | null {
  if (!scan) return null;
  const level = scan.lab_verdict?.level;
  const score = scan.lab_verdict?.score;
  const scored = typeof score === "number" ? ` · ${Math.round(score)}/100` : "";
  switch (scan.status) {
    case "uploading":
    case "queued":
      return { tone: "busy", label: "Waiting to process", progress: null };
    case "processing":
    case "cancelling":
      return scan.progress === null
        ? { tone: "busy", label: "Processing…", progress: null }
        : { tone: "busy", label: `Processing · ${Math.round((scan.progress || 0) * 100)} %`, progress: scan.progress || 0 };
    case "failed":
      return { tone: "err", label: "Processing failed", progress: null };
    case "cancelled":
      return { tone: "muted", label: "Processing cancelled", progress: null };
    default:
      if (level === "works") return { tone: "ok", label: `Twin ready · works${scored}`, progress: null };
      if (level === "partial") return { tone: "warn", label: `Twin ready · partly works${scored}`, progress: null };
      if (level === "failed") return { tone: "err", label: "Lab verdict: did not work", progress: null };
      return { tone: "ok", label: "Twin ready", progress: null };
  }
}

/** Scan states that can still change (worth polling). */
export const BUSY_SCAN = new Set(["uploading", "queued", "processing", "cancelling"]);

/** The scan line of a loaded scan sample: the polled scan when there is one, else what the sample list says. */
export function sampleScanInfo(sample: Pick<SampleInfo, "scan_status" | "lab_verdict">, scan: Parameters<typeof scanProgress>[0]): ScanProgress | null {
  if (scan) return scanProgress(scan);
  if (!sample.scan_status) return null;
  return scanProgress({ status: sample.scan_status, progress: null, lab_verdict: sample.lab_verdict ? { level: sample.lab_verdict } : null });
}

/** Megabytes the Load button still has to download (the server's download_mb; older servers: the full size). */
export const toDownloadMb = (s: Pick<SampleInfo, "download_mb" | "size_mb">) => (typeof s.download_mb === "number" ? s.download_mb : s.size_mb);
