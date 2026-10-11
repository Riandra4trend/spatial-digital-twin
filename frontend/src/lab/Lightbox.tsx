import { ChevronLeft, ChevronRight, ExternalLink, X, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from "react";
import { createPortal } from "react-dom";

import { IconButton } from "../components/ui";

export interface LightboxItem {
  key: string;
  url: string;
  label: string;
  /** Where it comes from ("Picking the sharpest frames"). */
  context?: string;
  width: number | null;
  height: number | null;
}

const FOCUSABLE = 'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Full-screen image viewer (always dark): caption, zoom (click the picture, or + / −) with panning by scroll or
 * drag, previous / next with the arrow keys or a swipe, Esc to close. Focus is trapped and returned to the opener.
 */
export function Lightbox({ items, index, onIndex, onClose }: {
  items: LightboxItem[]; index: number; onIndex: (i: number) => void; onClose: () => void;
}) {
  const item = items[Math.max(0, Math.min(items.length - 1, index))];
  const root = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(false);
  const [broken, setBroken] = useState(false);
  const focusAt = useRef<{ fx: number; fy: number } | null>(null);
  const swipe = useRef<{ x: number; y: number } | null>(null);
  const drag = useRef<{ x: number; y: number; sl: number; st: number; moved: boolean } | null>(null);
  const dragged = useRef(false);
  const many = items.length > 1;
  const go = (d: number) => onIndex((index + d + items.length) % items.length);

  useEffect(() => {
    setZoom(false);
    setBroken(false);
  }, [index]);

  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const body = document.body;
    const overflow = body.style.overflow;
    body.style.overflow = "hidden";
    root.current?.querySelector<HTMLElement>("[data-autofocus]")?.focus({ preventScroll: true });
    return () => {
      body.style.overflow = overflow;
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);

  const keyRef = useRef<(e: KeyboardEvent) => void>(() => {});
  keyRef.current = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      if (zoom) setZoom(false);
      else onClose();
    } else if (e.key === "ArrowRight" && many && !zoom) go(1);
    else if (e.key === "ArrowLeft" && many && !zoom) go(-1);
    else if (e.key === "+" || e.key === "=") setZoom(true);
    else if (e.key === "-") setZoom(false);
    else if (e.key === "Tab" && root.current) {
      const els = Array.from(root.current.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => el.getClientRects().length > 0);
      if (!els.length) return;
      const i = els.indexOf(document.activeElement as HTMLElement);
      if (e.shiftKey && i <= 0) {
        e.preventDefault();
        els[els.length - 1].focus();
      } else if (!e.shiftKey && i === els.length - 1) {
        e.preventDefault();
        els[0].focus();
      }
    }
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => keyRef.current(e);
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  // after zooming in, scroll so the point that was clicked stays in view
  useLayoutEffect(() => {
    const el = stage.current;
    const f = focusAt.current;
    if (!el || !zoom) return;
    const img = el.querySelector("img");
    if (!img) return;
    const fx = f?.fx ?? 0.5;
    const fy = f?.fy ?? 0.5;
    el.scrollLeft = Math.max(0, img.offsetWidth * fx - el.clientWidth / 2);
    el.scrollTop = Math.max(0, img.offsetHeight * fy - el.clientHeight / 2);
    focusAt.current = null;
  }, [zoom]);

  if (!item) return null;

  const onImageClick = (e: ReactMouseEvent<HTMLImageElement>) => {
    e.stopPropagation();
    if (dragged.current) {
      dragged.current = false; // the mouse button was released after panning, not a click
      return;
    }
    if (!zoom) {
      const r = e.currentTarget.getBoundingClientRect();
      focusAt.current = { fx: (e.clientX - r.left) / r.width, fy: (e.clientY - r.top) / r.height };
    }
    setZoom((z) => !z);
  };
  const onPointerDown = (e: ReactPointerEvent) => {
    const el = stage.current;
    if (zoom && e.pointerType === "mouse" && el) drag.current = { x: e.clientX, y: e.clientY, sl: el.scrollLeft, st: el.scrollTop, moved: false };
    else if (!zoom && e.pointerType !== "mouse") swipe.current = { x: e.clientX, y: e.clientY };
  };
  const onPointerMove = (e: ReactPointerEvent) => {
    const d = drag.current;
    const el = stage.current;
    if (!d || !el) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) d.moved = true;
    el.scrollLeft = d.sl - dx;
    el.scrollTop = d.st - dy;
  };
  const onPointerUp = (e: ReactPointerEvent) => {
    if (drag.current) {
      dragged.current = drag.current.moved;
      drag.current = null;
      return;
    }
    const s = swipe.current;
    swipe.current = null;
    if (!s || !many) return;
    const dx = e.clientX - s.x;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(e.clientY - s.y) * 1.5) go(dx < 0 ? 1 : -1);
  };
  const zoomWidth = Math.max(item.width ?? 0, (stage.current?.clientWidth ?? 800) * 1.8);
  const openable = !item.url.startsWith("data:") && !item.url.startsWith("blob:");

  return createPortal(
    <div ref={root} className="lab-lightbox" data-theme="dark" role="dialog" aria-modal="true" aria-label={item.label}
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="lab-lb-bar">
        <span className="lab-lb-count mono">{many ? `${index + 1} / ${items.length}` : ""}</span>
        <div className="lab-lb-tools">
          <IconButton variant="ghost" icon={zoom ? <ZoomOut /> : <ZoomIn />} label={zoom ? "Fit to the screen" : "Zoom in"} onClick={() => setZoom((z) => !z)} />
          {openable && (
            <a className="btn ghost icon" href={item.url} target="_blank" rel="noreferrer" aria-label="Open the original in a new tab" title="Open the original">
              <ExternalLink />
            </a>
          )}
          <IconButton variant="ghost" icon={<X />} label="Close" onClick={onClose} data-autofocus="" />
        </div>
      </div>
      <div ref={stage} className={`lab-lb-stage${zoom ? " zoomed" : ""}`} onMouseDown={(e) => e.target === e.currentTarget && !zoom && onClose()}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={() => { drag.current = null; swipe.current = null; }}>
        {broken ? (
          <div className="lab-lb-broken">This preview is no longer available.</div>
        ) : (
          <img key={item.key} src={item.url} alt={item.label} onClick={onImageClick} onError={() => setBroken(true)}
            style={zoom ? { width: zoomWidth, maxWidth: "none", maxHeight: "none" } : undefined} draggable={false} />
        )}
      </div>
      {many && !zoom && (
        <>
          <IconButton className="lab-lb-nav prev" icon={<ChevronLeft />} label="Previous picture" onClick={() => go(-1)} />
          <IconButton className="lab-lb-nav next" icon={<ChevronRight />} label="Next picture" onClick={() => go(1)} />
        </>
      )}
      <div className="lab-lb-caption">
        <b>{item.label}</b>
        <span>{[item.context, item.width && item.height ? `${item.width} × ${item.height} px` : null].filter(Boolean).join(" · ")}</span>
      </div>
    </div>,
    document.body,
  );
}
