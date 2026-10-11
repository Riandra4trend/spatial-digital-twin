import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

import { fetchArtifactJson, fetchLab, fetchScan, isMissingRoute, type LabResponse } from "../api/lab";
import type { LabMockState } from "./fixtures";
import { labFromScan, pollDelay } from "./model";

/** Size of an element (ResizeObserver), for SVG drawn at true pixel size. 0 × 0 until measured. */
export function useElementSize<T extends HTMLElement>(): [RefObject<T | null>, { width: number; height: number }] {
  const ref = useRef<T>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const r = el.getBoundingClientRect();
      const width = Math.round(r.width);
      const height = Math.round(r.height);
      setSize((s) => (s.width === width && s.height === height ? s : { width, height }));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, size];
}

/** True once the element has come near the viewport (and stays true): heavy previews load lazily. */
export function useInView<T extends HTMLElement>(margin = "240px"): [RefObject<T | null>, boolean] {
  const ref = useRef<T>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || seen) return;
    if (typeof IntersectionObserver === "undefined") {
      setSeen(true);
      return;
    }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setSeen(true);
        io.disconnect();
      }
    }, { rootMargin: margin });
    io.observe(el);
    return () => io.disconnect();
  }, [seen, margin]);
  return [ref, seen];
}

/** Current time, re-read every `ms` while `active` (running timers). */
export function useNow(active: boolean, ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [active, ms]);
  return now;
}

const jsonCache = new Map<string, { rev: string; data: unknown }>();

export interface ArtifactData<T> { data: T | null; error: Error | null; loading: boolean }

/**
 * JSON artifact by URL. Cached per URL; when `rev` changes (the run moved on) the file is revalidated, because the
 * backend rewrites some artifacts under the same URL (the camera path in the plan frame). Keeps showing the
 * previous data while revalidating.
 */
export function useArtifactJson<T>(url: string | null | undefined, rev = ""): ArtifactData<T> {
  const hit = url ? jsonCache.get(url) : undefined;
  const [state, setState] = useState<ArtifactData<T>>({ data: (hit?.data as T) ?? null, error: null, loading: !!url && !hit });
  useEffect(() => {
    if (!url) {
      setState({ data: null, error: null, loading: false });
      return;
    }
    const cached = jsonCache.get(url);
    if (cached) setState({ data: cached.data as T, error: null, loading: false });
    if (cached && cached.rev === rev) return;
    if (!cached) setState((s) => ({ ...s, loading: true, error: null }));
    const ctrl = new AbortController();
    fetchArtifactJson<T>(url, ctrl.signal)
      .then((data) => {
        jsonCache.set(url, { rev, data });
        setState({ data, error: null, loading: false });
      })
      .catch((e: Error) => {
        if (e.name !== "AbortError") setState((s) => ({ data: s.data, error: e, loading: false }));
      });
    return () => ctrl.abort();
  }, [url, rev]);
  return state;
}

export interface LabMock { state: LabMockState; play: boolean }

export interface LabData {
  lab: LabResponse | null;
  error: unknown;
  /** The last refresh failed; `lab` is the previous answer. */
  stale: boolean;
  /** The server has no Lab endpoint; `lab` was derived from the scan. */
  fallback: boolean;
  reload: () => void;
}

/**
 * Loads GET /scans/{id}/lab and keeps polling while the scan is being processed: every 1.5 s, every 5 s after
 * two minutes of watching, paused while the tab is hidden, stopped when the run has finished. With `mock`
 * (development builds only) the fixtures are served instead; `play` advances one stage every 2.2 s.
 */
export function useLab(scanId: string | undefined, mock: LabMock | null): LabData {
  const [lab, setLab] = useState<LabResponse | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [stale, setStale] = useState(false);
  const [fallback, setFallback] = useState(false);
  const [tick, setTick] = useState(0);
  const hasData = useRef(false);
  const mockState = mock?.state;
  const mockPlay = !!mock?.play;

  useEffect(() => {
    hasData.current = false;
    setLab(null);
    setError(null);
    setStale(false);
    setFallback(false);
  }, [scanId, mockState]);

  useEffect(() => {
    if (!scanId && !mockState) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let ctrl: AbortController | null = null;
    let waiting = false;
    let step = 0;
    const watchStart = Date.now();

    const schedule = (ms: number | null) => {
      if (!alive || ms === null) return;
      timer = setTimeout(run, ms);
    };
    const run = async () => {
      if (!alive) return;
      if (typeof document !== "undefined" && document.hidden) {
        waiting = true; // resumes on visibilitychange
        return;
      }
      ctrl?.abort();
      ctrl = new AbortController();
      try {
        let data: LabResponse;
        let derived = false;
        // import.meta.env.DEV is false in production builds, so the fixtures are not even bundled there
        if (import.meta.env.DEV && mockState) {
          const { labFixture } = await import("./fixtures");
          data = labFixture(mockState, mockPlay ? { step } : {});
        } else {
          try {
            data = await fetchLab(scanId!, ctrl.signal);
          } catch (e) {
            if (!isMissingRoute(e)) throw e;
            data = labFromScan(await fetchScan(scanId!, ctrl.signal));
            derived = true;
          }
        }
        if (!alive) return;
        hasData.current = true;
        setLab(data);
        setError(null);
        setStale(false);
        setFallback(derived);
        if (mockState) {
          if (mockPlay && step < 10) {
            step += 1;
            schedule(2200);
          }
          return;
        }
        schedule(pollDelay(data.scan.status, Date.now() - watchStart));
      } catch (e) {
        if (!alive || (e as Error)?.name === "AbortError") return;
        if (hasData.current) {
          setStale(true);
          schedule(5000);
        } else {
          setError(e);
        }
      }
    };
    const onVisible = () => {
      if (!document.hidden && waiting && alive) {
        waiting = false;
        clearTimeout(timer);
        run();
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    run();
    return () => {
      alive = false;
      clearTimeout(timer);
      ctrl?.abort();
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [scanId, mockState, mockPlay, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { lab, error, stale, fallback, reload };
}
