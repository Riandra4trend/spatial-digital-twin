// Camera pictures in the browser: live MJPEG previews, refreshed snapshots and calibration stills, all through the
// short-lived signed URLs of the cameras API (an <img> cannot send the Authorization header).
import { useEffect, useRef, useState, type RefObject } from "react";

import { camerasApi, isStreamSource, type CameraFull, type StillInfo, type StreamInfo } from "../api/cameras";

/**
 * Browsers open at most ~6 HTTP/1.1 connections per host and an MJPEG preview keeps one busy for as long as it plays,
 * so only a few previews stream at once; the others refresh snapshots instead and API calls are never starved.
 */
export const MAX_MJPEG = 3;
const slots = { used: 0, waiting: new Set<() => void>() };

/** True while this component holds one of the MJPEG slots (only requested while `want`). */
export function useMjpegSlot(want: boolean): boolean {
  const [held, setHeld] = useState(false);
  useEffect(() => {
    if (!want) return;
    let mine = false;
    const attempt = () => {
      if (mine || slots.used >= MAX_MJPEG) return;
      slots.used += 1;
      mine = true;
      slots.waiting.delete(attempt);
      setHeld(true);
    };
    slots.waiting.add(attempt);
    attempt();
    return () => {
      slots.waiting.delete(attempt);
      if (!mine) return;
      mine = false;
      slots.used -= 1;
      setHeld(false);
      for (const next of [...slots.waiting]) {
        if (slots.used >= MAX_MJPEG) break;
        next();
      }
    };
  }, [want]);
  return want && held;
}

/** Slots currently in use (for tests and debugging). */
export const mjpegSlotsInUse = () => slots.used;

/** True while the element is on screen (or close to it). */
export function useOnScreen(ref: RefObject<Element | null>, margin = "120px"): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (typeof IntersectionObserver === "undefined") {
      setOn(true);
      return;
    }
    const io = new IntersectionObserver((entries) => setOn(entries.some((e) => e.isIntersecting)), { rootMargin: margin });
    io.observe(el);
    return () => io.disconnect();
  }, [ref, margin]);
  return on;
}

/**
 * Signed preview and snapshot URLs of a streaming camera (camera:manage only), refreshed every 4 minutes (they stay
 * valid for at least 10) and whenever the stream state changes.
 */
export function useStreamInfo(cam: CameraFull, enabled: boolean): StreamInfo | null {
  const [info, setInfo] = useState<StreamInfo | null>(null);
  const state = cam.stream?.state;
  const active = enabled && isStreamSource(cam.source);
  useEffect(() => {
    if (!active) {
      setInfo(null);
      return;
    }
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = () => {
      camerasApi.stream(cam.id)
        .then((s) => alive && setInfo(s))
        .catch(() => alive && setInfo(null))
        .finally(() => {
          if (alive) timer = setTimeout(load, 4 * 60_000);
        });
    };
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [cam.id, active, state]);
  return info;
}

/** The stored calibration still of a camera, or null (camera:manage only). */
export function useStill(cameraId: string, enabled: boolean, version = 0): StillInfo | null {
  const [still, setStill] = useState<StillInfo | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    camerasApi.still(cameraId).then((s) => alive && setStill(s)).catch(() => alive && setStill(null));
    return () => {
      alive = false;
    };
  }, [cameraId, enabled, version]);
  return still;
}

/**
 * The newest image behind a signed snapshot URL, fetched as a blob and swapped in only once loaded (no flicker).
 * With `everyMs` it refreshes while `active`; `missing` turns true when the server has no image (404).
 */
export function useSnapshot(url: string | null, everyMs: number | null, active: boolean): { src: string | null; missing: boolean } {
  const [src, setSrc] = useState<string | null>(null);
  const [missing, setMissing] = useState(false);
  const current = useRef<string | null>(null);
  useEffect(() => () => {
    if (current.current) URL.revokeObjectURL(current.current);
  }, []);
  useEffect(() => {
    if (!url || !active) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const ctrl = new AbortController();
    const load = async () => {
      try {
        const res = await fetch(url, { cache: "no-store", signal: ctrl.signal });
        if (!alive) return;
        if (res.ok) {
          const blob = await res.blob();
          if (!alive) return;
          const next = URL.createObjectURL(blob);
          const prev = current.current;
          current.current = next;
          setSrc(next);
          setMissing(false);
          if (prev) setTimeout(() => URL.revokeObjectURL(prev), 1000);
        } else if (res.status === 404) {
          setMissing(true);
        }
      } catch {
        /* network hiccup or aborted: keep the last picture */
      }
      if (alive && everyMs) timer = setTimeout(load, everyMs);
    };
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [url, everyMs, active]);
  return { src, missing };
}
