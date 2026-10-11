import { useLayoutEffect, useRef, useState } from "react";

/** Width of an element in CSS px, kept up to date with a ResizeObserver (`fallback` until it is measured). */
export function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const w0 = Math.round(el.getBoundingClientRect().width);
    if (w0 > 0) setWidth(w0);
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.round(entry.contentRect.width);
      if (w > 0) setWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}
