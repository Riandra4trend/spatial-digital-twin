import { useCallback, useEffect, useRef, useState } from "react";

import { camerasApi, type CameraFull } from "../api/cameras";
import { useDocumentVisible } from "../live/data";

/**
 * The cameras of a space, kept fresh: every 3 s while any camera is connecting, live or waiting for its device, every
 * 12 s otherwise, never while the tab is hidden. `upsert` / `drop` apply a mutation result right away.
 */
export function useCameraList(spaceId: string | undefined) {
  const [data, setData] = useState<CameraFull[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const visible = useDocumentVisible();
  const seq = useRef(0);

  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (!spaceId) return;
    const my = ++seq.current;
    const ctrl = new AbortController();
    camerasApi.list(spaceId, ctrl.signal)
      .then((d) => {
        if (my !== seq.current) return;
        setData(d);
        setError(null);
      })
      .catch((e) => {
        if (my !== seq.current || (e as Error).name === "AbortError") return;
        setError(e);
      })
      .finally(() => {
        if (my === seq.current) setLoading(false);
      });
    return () => ctrl.abort();
  }, [spaceId, tick]);

  const busy = (data || []).some((c) => ["connecting", "running", "waiting_device"].includes(c.stream?.state ?? "") || c.status === "calibrating");
  useEffect(() => {
    if (!visible || !spaceId || (error && !data)) return;
    const t = setTimeout(reload, busy ? 3000 : 12_000);
    return () => clearTimeout(t);
  }, [visible, spaceId, busy, data, error, reload]);

  const upsert = useCallback((cam: CameraFull) => {
    setData((list) => {
      if (!list) return [cam];
      const i = list.findIndex((c) => c.id === cam.id);
      return i < 0 ? [...list, cam] : list.map((c) => (c.id === cam.id ? cam : c));
    });
  }, []);
  const drop = useCallback((id: string) => setData((list) => (list ? list.filter((c) => c.id !== id) : list)), []);

  return { data, error, loading: loading && !data, reload, upsert, drop };
}

/**
 * Polls one camera every 2 s while `active` and returns it; `live` turns true once its stream runs (a browser device
 * connected, a URL camera delivered frames).
 */
export function useCameraWatch(cameraId: string | null, active: boolean): { camera: CameraFull | null; live: boolean } {
  const [camera, setCamera] = useState<CameraFull | null>(null);
  useEffect(() => {
    if (!cameraId || !active) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = () => {
      camerasApi.get(cameraId)
        .then((c) => alive && setCamera(c))
        .catch(() => { /* keep polling */ })
        .finally(() => {
          if (alive) timer = setTimeout(load, 2000);
        });
    };
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [cameraId, active]);
  return { camera, live: camera?.stream?.state === "running" };
}
