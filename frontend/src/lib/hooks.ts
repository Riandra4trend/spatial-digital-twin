import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api/client";
import type { LibraryItem } from "../api/types";

export interface AsyncState<T> { data: T | null; error: Error | null; loading: boolean; reload: () => void; setData: (d: T | null) => void }

/** Loads data for a component; reloads when ``deps`` change, ignores stale responses. */
export function useAsync<T>(fn: () => Promise<T>, deps: unknown[]): AsyncState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const seq = useRef(0);
  useEffect(() => {
    const my = ++seq.current;
    setLoading(true);
    setError(null);
    fn().then((d) => { if (my === seq.current) setData(d); })
      .catch((e) => { if (my === seq.current) setError(e); })
      .finally(() => { if (my === seq.current) setLoading(false); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, loading, reload, setData };
}

/** Repeats ``fn`` every ``ms`` while ``active`` (job / scan / run progress). */
export function usePoll(fn: () => void | Promise<void>, ms: number, active: boolean) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const loop = async () => {
      try { await ref.current(); } catch { /* keep polling */ }
      if (!stop) timer = setTimeout(loop, ms);
    };
    timer = setTimeout(loop, ms);
    return () => { stop = true; clearTimeout(timer); };
  }, [ms, active]);
}

export function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

const libraryCache = new Map<string, Promise<LibraryItem[]>>();

export function useLibrary(spaceType?: string) {
  const key = spaceType || "*";
  if (!libraryCache.has(key)) {
    const p = api.get<{ items: LibraryItem[] }>("/library", { space_type: spaceType }).then((r) => r.items);
    p.catch(() => libraryCache.delete(key));
    libraryCache.set(key, p);
  }
  return useAsync(() => libraryCache.get(key)!, [key]);
}

let allItems: Map<string, LibraryItem> | null = null;
export async function libraryIndex(): Promise<Map<string, LibraryItem>> {
  if (!allItems) {
    const r = await api.get<{ items: LibraryItem[] }>("/library");
    allItems = new Map(r.items.map((i) => [i.id, i]));
  }
  return allItems;
}

export function useLibraryIndex() {
  return useAsync(libraryIndex, []);
}

export function useKey(handler: (e: KeyboardEvent) => void, deps: unknown[] = []) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
      handler(e);
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}
