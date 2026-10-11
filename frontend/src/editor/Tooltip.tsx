import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import "./tooltip.css";

const OPEN_DELAY_MS = 420;
/** After one tooltip closes, the next opens at once (scanning along a toolbar). */
const WARM_MS = 650;
let lastClosed = 0;

/**
 * Hover and keyboard-focus tooltip for compact controls (icon buttons, segmented tools). It is rendered into
 * <body> with fixed positioning, so a horizontally scrolling toolbar never clips it, and it flips above the control
 * near the bottom of the screen. Touch input never opens it: the control's own aria-label names it there.
 * Wrapping a Popover is fine: events coming from its portaled panel are ignored, and no tooltip opens while the
 * popover is expanded.
 */
export function Tip({ content, children, className }: { content: ReactNode; children: ReactNode; className?: string }) {
  const anchor = useRef<HTMLSpanElement>(null);
  const bubble = useRef<HTMLDivElement>(null);
  const timer = useRef<number | undefined>(undefined);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ left: number; top: number; above: boolean } | null>(null);

  const close = useCallback(() => {
    window.clearTimeout(timer.current);
    setOpen((was) => {
      if (was) lastClosed = Date.now();
      return false;
    });
    setPos(null);
  }, []);

  const openSoon = (delay: number) => {
    window.clearTimeout(timer.current);
    if (anchor.current?.querySelector('[aria-expanded="true"]')) return;
    timer.current = window.setTimeout(() => setOpen(true), Date.now() - lastClosed < WARM_MS ? 0 : delay);
  };

  useLayoutEffect(() => {
    if (!open) return;
    const a = anchor.current?.getBoundingClientRect();
    const b = bubble.current;
    if (!a || !b) return;
    const gap = 8;
    const left = Math.max(8, Math.min(a.left + a.width / 2 - b.offsetWidth / 2, window.innerWidth - b.offsetWidth - 8));
    const below = a.bottom + gap;
    const above = below + b.offsetHeight > window.innerHeight - 8 && a.top - gap - b.offsetHeight >= 8;
    setPos({ left, top: above ? a.top - gap - b.offsetHeight : below, above });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", close, true);
    window.addEventListener("blur", close);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("blur", close);
    };
  }, [open, close]);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const fromAnchor = (t: EventTarget | null) => t instanceof Node && !!anchor.current?.contains(t);
  return (
    <span ref={anchor} className={className ? `tip-anchor ${className}` : "tip-anchor"}
      onPointerEnter={(e) => {
        if (e.pointerType !== "touch" && fromAnchor(e.target)) openSoon(OPEN_DELAY_MS);
      }}
      onPointerLeave={close}
      onPointerDown={close}
      onFocus={(e) => {
        if (fromAnchor(e.target) && (e.target as HTMLElement).matches?.(":focus-visible")) openSoon(0);
      }}
      onBlur={close}>
      {children}
      {open && createPortal(
        <div ref={bubble} role="tooltip" className="tip" data-placement={pos?.above ? "above" : "below"}
          style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: "hidden" }}>
          {content}
        </div>,
        document.body,
      )}
    </span>
  );
}

/** Tooltip body: a bold title, an optional sentence and an optional keyboard shortcut. */
export function TipText({ title, hint, keys }: { title: ReactNode; hint?: ReactNode; keys?: string | string[] }) {
  const list = keys === undefined ? [] : Array.isArray(keys) ? keys : [keys];
  return (
    <>
      <span className="tip-title">
        <span>{title}</span>
        {list.filter(Boolean).map((k) => <kbd key={k}>{k}</kbd>)}
      </span>
      {hint && <span className="tip-hint">{hint}</span>}
    </>
  );
}
