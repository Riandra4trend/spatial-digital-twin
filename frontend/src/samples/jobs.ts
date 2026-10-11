import { useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { jobsApi } from "../api/samples";
import type { Job } from "../api/types";

const FINISHED = new Set(["done", "failed", "cancelled"]);

/** True once a job can no longer change (done, failed or cancelled). */
export function isJobFinished(status: string | null | undefined): boolean {
  return !!status && FINISHED.has(status);
}

/**
 * A job error made readable: the first line only (the backend appends a traceback), without the exception class
 * ("RuntimeError: download failed" → "Download failed").
 */
export function friendlyJobError(error: string | null | undefined): string | null {
  if (!error) return null;
  const first = error.split("\n").map((l) => l.trim()).find(Boolean) ?? "";
  const text = first.replace(/^(?:[A-Za-z_][\w.]*?(?:Error|Exception|Cancelled|Failure|Interrupt|Exit)):\s*/, "").trim();
  if (!text) return null;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** "Downloading · 41 %"-style line for a running job: its message, else its stage, else a waiting note. */
export function jobProgressText(job: Pick<Job, "status" | "stage" | "message"> | null | undefined): string {
  if (!job) return "Starting…";
  if (job.status === "queued") return "Waiting for a free worker…";
  const text = (job.message || job.stage || "").trim();
  if (!text) return "Working…";
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * Polls `GET /jobs/{id}` every `intervalMs` until the job finishes, then calls `onFinish` once. Network hiccups
 * back off and retry; a 404 (or 8 failures in a row) stops polling and is returned as `error`.
 * Pass `null` to stop watching.
 */
export function useJob(jobId: string | null | undefined, onFinish?: (job: Job) => void, intervalMs = 1200) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const finish = useRef(onFinish);
  finish.current = onFinish;

  useEffect(() => {
    setJob(null);
    setError(null);
    if (!jobId) return;
    let alive = true;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ctrl = new AbortController();
    const tick = async () => {
      try {
        const j = await jobsApi.get(jobId, ctrl.signal);
        if (!alive) return;
        failures = 0;
        setJob(j);
        if (isJobFinished(j.status)) {
          finish.current?.(j);
          return;
        }
      } catch (e) {
        if (!alive || (e as Error).name === "AbortError") return;
        failures += 1;
        if ((e instanceof ApiError && e.status === 404) || failures >= 8) {
          setError(e instanceof ApiError && e.status === 404 ? new Error("This job no longer exists.") : (e as Error));
          return;
        }
      }
      timer = setTimeout(tick, failures ? Math.min(10_000, intervalMs * 2 ** failures) : intervalMs);
    };
    void tick();
    return () => {
      alive = false;
      ctrl.abort();
      if (timer) clearTimeout(timer);
    };
  }, [jobId, intervalMs]);

  return { job, error };
}

/** Whether the page is visible (polling pauses in background tabs). */
export function usePageVisible(): boolean {
  const [visible, setVisible] = useState(() => typeof document === "undefined" || document.visibilityState !== "hidden");
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", on);
    return () => document.removeEventListener("visibilitychange", on);
  }, []);
  return visible;
}
