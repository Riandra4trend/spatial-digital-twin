import { useCallback, useEffect, useRef, useState } from "react";
import { useBlocker, useNavigate, type Blocker } from "react-router-dom";

import type { UploadProgress } from "../api/client";
import type { Scan } from "../api/types";
import { celebrate } from "../components/celebrate";
import { Modal } from "../components/ui";
import { toast } from "../store/toast";
import { RateMeter } from "./rate";

export type UploadPhase = "idle" | "uploading" | "paused" | "error" | "done";

export interface UploadState {
  phase: UploadPhase;
  progress: UploadProgress | null;
  /** bytes per second, smoothed */
  rate: number | null;
  /** seconds left at the current speed */
  eta: number | null;
  error: unknown;
}

export type UploadRun = (o: { signal: AbortSignal; onProgress: (p: UploadProgress) => void }) => Promise<Scan>;

const IDLE: UploadState = { phase: "idle", progress: null, rate: null, eta: null, error: null };

/**
 * State of one capture upload: progress with speed and time left, pause (abort) and resume (run again with the
 * same files), a guard against leaving the page mid-upload, and on success the celebration and the jump to the
 * scan's Pipeline Lab. Attach `anchor` to the element the confetti should burst from.
 */
export function useUploadFlow() {
  const nav = useNavigate();
  const [state, setState] = useState<UploadState>(IDLE);
  const ctrl = useRef<AbortController | null>(null);
  const meter = useRef(new RateMeter());
  const busyRef = useRef(false);
  const anchor = useRef<HTMLDivElement | null>(null);

  const busy = state.phase === "uploading";
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    busyRef.current && (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search));

  useEffect(() => {
    if (!busy) return;
    const onUnload = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", onUnload);
    return () => window.removeEventListener("beforeunload", onUnload);
  }, [busy]);

  // Leaving the panel pauses the upload; it resumes when the same files are uploaded again.
  useEffect(() => () => ctrl.current?.abort(), []);

  const start = useCallback(async (run: UploadRun) => {
    ctrl.current?.abort();
    const c = new AbortController();
    ctrl.current = c;
    meter.current.reset();
    busyRef.current = true;
    setState({ ...IDLE, phase: "uploading" });
    try {
      const scan = await run({
        signal: c.signal,
        onProgress: (p) => {
          meter.current.push(p.sent, performance.now());
          const uploading = p.phase === "uploading";
          setState({ phase: "uploading", progress: p, rate: uploading ? meter.current.rate() : null, eta: uploading ? meter.current.eta(p.total - p.sent) : null, error: null });
        },
      });
      busyRef.current = false;
      setState((s) => ({ ...s, phase: "done", rate: null, eta: null }));
      const r = anchor.current?.getBoundingClientRect();
      celebrate(r && r.width ? { x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 60) } : undefined);
      toast.success("Upload complete — processing started");
      nav(`/scans/${scan.id}`);
    } catch (error) {
      busyRef.current = false;
      if ((error as Error)?.name === "AbortError") setState((s) => ({ ...s, phase: "paused", rate: null, eta: null }));
      else setState((s) => ({ ...s, phase: "error", rate: null, eta: null, error }));
    }
  }, [nav]);

  const pause = useCallback(() => ctrl.current?.abort(), []);
  const reset = useCallback(() => {
    ctrl.current?.abort();
    busyRef.current = false;
    setState(IDLE);
  }, []);

  return { state, start, pause, reset, anchor, blocker };
}

export type UploadFlow = ReturnType<typeof useUploadFlow>;

/** True while files must not change: uploading, or done and on the way to the Lab. */
export const uploadLocked = (flow: UploadFlow) => flow.state.phase === "uploading" || flow.state.phase === "done";

/** Asks before leaving a page while an upload runs (leaving pauses it; it can resume later). */
export function LeaveUploadGuard({ blocker }: { blocker: Blocker }) {
  if (blocker.state !== "blocked") return null;
  return (
    <Modal title="Your upload is still running" size="sm" onClose={() => blocker.reset?.()} footer={<>
      <button type="button" className="btn" onClick={() => blocker.proceed?.()}>Pause and leave</button>
      <button type="button" className="btn primary" onClick={() => blocker.reset?.()}>Stay here</button>
    </>}>
      <p className="muted">If you leave now, the upload pauses. Choose the same files again later and it continues where it stopped.</p>
    </Modal>
  );
}
