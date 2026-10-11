import { useCallback, useSyncExternalStore } from "react";

function subscribe(query: string, onChange: () => void): () => void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => {};
  const mq = window.matchMedia(query);
  mq.addEventListener("change", onChange);
  return () => mq.removeEventListener("change", onChange);
}

/** Live `matchMedia(query).matches` (false without a DOM). */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    useCallback((cb: () => void) => subscribe(query, cb), [query]),
    () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches,
    () => false,
  );
}
