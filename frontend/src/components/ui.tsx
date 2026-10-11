import {
  Box,
  Cctv,
  ChartColumn,
  Check,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Copy,
  FlaskConical,
  Images,
  Info,
  Radio,
  RotateCw,
  Upload,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  cloneElement,
  Fragment,
  isValidElement,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";

import { toast, useToasts } from "../store/toast";
import { Orbi } from "./brand";

const clamp01 = (v: number) => (Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0);
const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

/** Human text for anything thrown. */
export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : typeof error === "string" ? error : String(error);
}

/** Sets `document.title` to "<title> · Spatial Twin" while the calling component is mounted. */
export function useDocumentTitle(title?: string | null) {
  useEffect(() => {
    if (!title) return;
    const previous = document.title;
    document.title = `${title} · Spatial Twin`;
    return () => {
      document.title = previous;
    };
  }, [title]);
}

// ---------------------------------------------------------------------------------------------------------------
// Feedback: spinner, loading, errors, progress
// ---------------------------------------------------------------------------------------------------------------

export function Spinner({ label }: { label?: string }) {
  return <span className="row"><span className="spin" />{label && <span className="muted">{label}</span>}</span>;
}

/** Full-width loading state with Orbi thinking. Marked aria-busy so screenshot tools wait for it. */
export function Loading({ what = "Loading" }: { what?: string }) {
  return (
    <div className="loading" role="status" aria-live="polite" aria-busy="true">
      <Orbi mood="thinking" size={76} />
      <span>{what}…</span>
    </div>
  );
}

export function ErrorBox({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return (
    <div className="error-box row" role="alert">
      <CircleAlert className="box-icon" size={18} />
      <span className="grow">{errorText(error)}</span>
      {retry && <button type="button" className="btn sm" onClick={retry}><RotateCw />Try again</button>}
    </div>
  );
}

export function Progress({ value, label, shimmer }: { value: number; label?: string | null; shimmer?: boolean }) {
  const pct = Math.round(clamp01(value) * 100);
  return (
    <div className="progress-wrap">
      <div className={cx("progress", shimmer && "shimmer")} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label={label || "Progress"}>
        <div style={{ width: `${pct}%` }} />
      </div>
      {label && <span className="small muted">{label}</span>}
    </div>
  );
}

/** Circular progress (0-1). `value` null or NaN spins indeterminately. Children replace the percentage label. */
export function ProgressRing({ value, size = 44, stroke = 5, children, tone = "sunset" }: {
  value: number | null; size?: number; stroke?: number; children?: ReactNode; tone?: "sunset" | "holo" | "ok";
}) {
  const gid = `ring${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const indeterminate = value === null || !Number.isFinite(value);
  const v = indeterminate ? 0.28 : clamp01(value as number);
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const stops = tone === "holo" ? ["#6E54F5", "#3BA7F5"] : tone === "ok" ? ["#22B796", "#3DD6B5"] : ["#FF9A4D", "#FF5E8A"];
  const label = children ?? (!indeterminate && size >= 40 ? `${Math.round(v * 100)}%` : null);
  return (
    <div className={cx("ring", indeterminate && "indeterminate")} style={{ width: size, height: size }} role="progressbar"
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={indeterminate ? undefined : Math.round(v * 100)}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
        <defs>
          <linearGradient id={gid} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor={stops[0]} />
            <stop offset="1" stopColor={stops[1]} />
          </linearGradient>
        </defs>
        <circle className="ring-track" cx={size / 2} cy={size / 2} r={r} strokeWidth={stroke} fill="none" />
        <circle className="ring-fill" cx={size / 2} cy={size / 2} r={r} strokeWidth={stroke} fill="none" stroke={`url(#${gid})`}
          strokeLinecap="round" strokeDasharray={c} strokeDashoffset={c * (1 - v)} />
      </svg>
      {label !== null && <span className="ring-label">{label}</span>}
    </div>
  );
}

export function Skeleton({ width = "100%", height = 14, radius, className, style }: {
  width?: number | string; height?: number | string; radius?: number | string; className?: string; style?: CSSProperties;
}) {
  return <span className={cx("skeleton", className)} aria-hidden="true" style={{ width, height, borderRadius: radius, ...style }} />;
}

// ---------------------------------------------------------------------------------------------------------------
// Status badges and chips
// ---------------------------------------------------------------------------------------------------------------

export type Tone = "default" | "ok" | "warn" | "err" | "holo" | "sunset";

/** Badge modifier per status (scans, twins, options, jobs, cameras, streams, Lab stages, samples). */
const STATUS: Record<string, string> = {
  published: "ok", approved: "ok", done: "ok", ready: "ok", calibrated: "ok", works: "ok", loaded: "ok", confirmed: "ok",
  live: "live", running: "info pulse", processing: "info pulse", uploading: "info pulse", cancelling: "info pulse",
  connecting: "info shimmer", loading: "info pulse", calibrating: "info pulse",
  queued: "info", proposed: "info", fetched: "info",
  review: "warn", uncalibrated: "warn", calibration_poor: "warn", partial: "warn", waiting_device: "warn", changes_requested: "warn",
  failed: "err", rejected: "err", calibration_failed: "err", error: "err",
  draft: "", archived: "", cancelled: "", offline: "", stopped: "", idle: "", pending: "", skipped: "", not_fetched: "",
};

const STATUS_LABEL: Record<string, string> = { waiting_device: "waiting for device", not_fetched: "not downloaded" };

/** The badge modifier classes for a status ("ok", "warn", "err", "info pulse", "live", or ""). */
export function statusTone(status: string): string {
  return STATUS[status] ?? "";
}

export function StatusBadge({ status, label }: { status: string; label?: ReactNode }) {
  return <span className={cx("badge", STATUS[status])}>{label ?? STATUS_LABEL[status] ?? status.replace(/_/g, " ")}</span>;
}

export function Chip({ tone, icon, children, title, className }: {
  tone?: Tone | "info"; icon?: ReactNode; children?: ReactNode; title?: string; className?: string;
}) {
  return <span className={cx("chip", tone && tone !== "default" && tone, className)} title={title}>{icon}{children}</span>;
}

// ---------------------------------------------------------------------------------------------------------------
// Toasts
// ---------------------------------------------------------------------------------------------------------------

const TOAST_ICON: Record<string, LucideIcon> = { info: Info, success: CircleCheck, error: CircleAlert };

export function Toasts() {
  const { toasts, dismiss } = useToasts();
  return (
    <div className="toasts" aria-live="polite">
      {toasts.map((t) => {
        const Icon = TOAST_ICON[t.kind] ?? Info;
        return (
          <div key={t.id} className={`toast ${t.kind}`} role={t.kind === "error" ? "alert" : "status"} onClick={() => dismiss(t.id)} title="Dismiss">
            <span className="toast-icon"><Icon /></span>
            <span className="toast-text">{t.text}</span>
          </div>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Dialogs
// ---------------------------------------------------------------------------------------------------------------

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
const modalStack: number[] = [];
let modalSeq = 0;
let scrollLocks = 0;
let savedBodyStyle: { overflow: string; paddingRight: string } | null = null;

function lockScroll() {
  if (scrollLocks++ > 0) return;
  const body = document.body;
  const gap = window.innerWidth - document.documentElement.clientWidth;
  savedBodyStyle = { overflow: body.style.overflow, paddingRight: body.style.paddingRight };
  body.style.overflow = "hidden";
  if (gap > 0) body.style.paddingRight = `${gap}px`;
}

function unlockScroll() {
  if (--scrollLocks > 0 || !savedBodyStyle) return;
  document.body.style.overflow = savedBodyStyle.overflow;
  document.body.style.paddingRight = savedBodyStyle.paddingRight;
  savedBodyStyle = null;
}

function visibleFocusables(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => el.getClientRects().length > 0);
}

/**
 * Modal dialog, rendered into <body> (so it is never clipped or offset by a transformed or blurred ancestor).
 * Esc and a backdrop click close it, Tab is trapped inside, focus returns to the opener. Below 560 px it becomes a
 * bottom sheet. `size`: sm 420 px, md 560 px (default), lg 920 px (`wide` is the same as lg).
 */
export function Modal({ title, onClose, children, wide, footer, size }: {
  title: ReactNode; onClose: () => void; children: ReactNode; wide?: boolean; footer?: ReactNode; size?: "sm" | "md" | "lg";
}) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const titleId = useId();
  useEffect(() => {
    const id = ++modalSeq;
    modalStack.push(id);
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    lockScroll();
    const dialog = ref.current;
    if (dialog && !dialog.contains(document.activeElement)) {
      const field = dialog.querySelector<HTMLElement>('input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled])');
      (field ?? dialog).focus({ preventScroll: true });
    }
    const onKey = (e: KeyboardEvent) => {
      if (modalStack[modalStack.length - 1] !== id || !dialog) return;
      if (e.key === "Escape") {
        e.preventDefault();
        closeRef.current();
      } else if (e.key === "Tab") {
        const items = visibleFocusables(dialog);
        if (!items.length) {
          e.preventDefault();
          return;
        }
        const first = items[0];
        const last = items[items.length - 1];
        const active = document.activeElement;
        if (e.shiftKey && (active === first || active === dialog || !dialog.contains(active))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (active === last || !dialog.contains(active))) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      const i = modalStack.indexOf(id);
      if (i >= 0) modalStack.splice(i, 1);
      unlockScroll();
      if (opener && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);
  const sizeClass = size === "sm" ? "sm" : size === "lg" || wide ? "wide" : "";
  return createPortal(
    <div className="modal-bg" onMouseDown={(e) => e.target === e.currentTarget && closeRef.current()}>
      <div ref={ref} className={cx("modal", sizeClass)} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <div className="modal-head">
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="btn ghost icon sm" onClick={() => closeRef.current()} aria-label="Close"><X /></button>
        </div>
        {children}
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/** Confirmation dialog; errors thrown by `onConfirm` are shown as a toast and keep the dialog open. */
export function Confirm({ title, text, confirmLabel = "Confirm", danger, onConfirm, onClose }: {
  title: string; text: ReactNode; confirmLabel?: string; danger?: boolean; onConfirm: () => Promise<void> | void; onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal title={title} size="sm" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose} disabled={busy}>Cancel</button>
      <button type="button" className={cx("btn primary", danger && "danger")} disabled={busy} onClick={async () => {
        setBusy(true);
        try {
          await onConfirm();
          onClose();
        } catch (e) {
          toast.error(e);
        } finally {
          setBusy(false);
        }
      }}>{busy ? <span className="spin" /> : confirmLabel}</button>
    </>}>
      <div className="muted">{text}</div>
    </Modal>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Popover (click to open; closes on outside click and Esc; focus-managed)
// ---------------------------------------------------------------------------------------------------------------

interface TriggerProps {
  onClick?: (e: ReactMouseEvent<HTMLElement>) => void;
  "aria-expanded"?: boolean;
  "aria-haspopup"?: "dialog" | "menu" | boolean;
  "aria-controls"?: string;
}

/**
 * Floating panel anchored to `trigger` (an element such as `<button className="btn sm">Layers</button>`, or any
 * node, which is then wrapped in a button). Rendered into <body> with fixed positioning, flips above the trigger
 * when there is no room below. `children` may be a function receiving `close()`. Use `.menu` / `.menu-item`
 * classes inside for menus.
 */
export function Popover({ trigger, children, align = "start", label, className, role = "dialog" }: {
  trigger: ReactElement<TriggerProps> | ReactNode;
  children: ReactNode | ((close: () => void) => ReactNode);
  align?: "start" | "center" | "end";
  label?: string;
  className?: string;
  role?: "dialog" | "menu";
}) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number; above: boolean } | null>(null);
  const anchor = useRef<HTMLSpanElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const panelId = useId();

  const close = useCallback((refocus = true) => {
    setOpen(false);
    setPos(null);
    if (refocus) anchor.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus({ preventScroll: true });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const a = anchor.current?.getBoundingClientRect();
      const p = panel.current;
      if (!a || !p) return;
      const gap = 8;
      const pw = p.offsetWidth;
      const ph = p.offsetHeight;
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      let left = align === "end" ? a.right - pw : align === "center" ? a.left + a.width / 2 - pw / 2 : a.left;
      left = Math.max(8, Math.min(left, vw - pw - 8));
      let top = a.bottom + gap;
      let above = false;
      if (top + ph > vh - 8 && a.top - gap - ph >= 8) {
        top = a.top - gap - ph;
        above = true;
      }
      setPos({ top, left, above });
    };
    place();
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(place);
    if (panel.current) ro?.observe(panel.current);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      ro?.disconnect();
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [open, align]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (e: PointerEvent) => {
      const t = e.target as Node;
      if (panel.current?.contains(t) || anchor.current?.contains(t)) return;
      close(false);
    };
    // Capture phase, so an enclosing Modal (window listener) does not also react to Esc / Tab.
    const onKey = (e: KeyboardEvent) => {
      const p = panel.current;
      if (e.key === "Escape") {
        e.stopPropagation();
        close();
      } else if (e.key === "Tab" && p && p.contains(document.activeElement)) {
        e.stopPropagation();
        const items = visibleFocusables(p);
        if (!items.length) return;
        const i = items.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey ? i <= 0 : i === items.length - 1) {
          e.preventDefault();
          items[e.shiftKey ? items.length - 1 : 0].focus();
        }
      }
    };
    document.addEventListener("pointerdown", onPointer, true);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", onPointer, true);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open, close]);

  const placed = pos !== null;
  useEffect(() => {
    if (!open || !placed) return;
    const p = panel.current;
    (p?.querySelector<HTMLElement>('[aria-checked="true"]') ?? p?.querySelector<HTMLElement>(FOCUSABLE) ?? p)?.focus({ preventScroll: true });
  }, [open, placed]);

  const toggle = () => (open ? close(false) : setOpen(true));
  const a11y = { "aria-expanded": open, "aria-haspopup": role, "aria-controls": open ? panelId : undefined } as const;
  const triggerEl = isValidElement<TriggerProps>(trigger)
    ? cloneElement(trigger, {
      ...a11y,
      onClick: (e: ReactMouseEvent<HTMLElement>) => {
        trigger.props.onClick?.(e);
        toggle();
      },
    })
    : <button type="button" className="btn" onClick={toggle} {...a11y}>{trigger}</button>;

  const onPanelKey = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (role !== "menu" || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
    const items = panel.current ? visibleFocusables(panel.current) : [];
    if (!items.length) return;
    e.preventDefault();
    const i = items.indexOf(document.activeElement as HTMLElement);
    items[(i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
  };

  return (
    <>
      <span ref={anchor} className="pop-anchor">{triggerEl}</span>
      {open && createPortal(
        <div ref={panel} id={panelId} role={role} aria-label={label} tabIndex={-1} className={cx("popover", className)}
          data-placement={pos?.above ? "above" : "below"} onKeyDown={onPanelKey}
          // the panel is portaled but React events still bubble to the trigger's parents (cards, links): stop them here
          onClick={(e) => e.stopPropagation()}
          style={pos ? { top: pos.top, left: pos.left } : { top: 0, left: 0, visibility: "hidden" }}>
          {typeof children === "function" ? children(() => close()) : children}
        </div>,
        document.body,
      )}
    </>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Form helpers
// ---------------------------------------------------------------------------------------------------------------

export function Field({ label, hint, children }: { label: ReactNode; hint?: ReactNode; children: ReactNode }) {
  return <label className="field">{label}{children}{hint && <span className="field-hint">{hint}</span>}</label>;
}

/** Number input that only commits valid finite values (and on blur/enter, not on every keystroke). */
export function NumberInput({ value, onCommit, step = 0.01, min, max, disabled, suffix }: {
  value: number; onCommit: (v: number) => void; step?: number; min?: number; max?: number; disabled?: boolean; suffix?: string;
}) {
  const [text, setText] = useState(String(Number(value.toFixed(4))));
  useEffect(() => setText(String(Number(value.toFixed(4)))), [value]);
  const commit = () => {
    const v = Number(text);
    if (!Number.isFinite(v) || (min !== undefined && v < min) || (max !== undefined && v > max)) {
      setText(String(Number(value.toFixed(4))));
      return;
    }
    if (v !== value) onCommit(v);
  };
  return (
    <span className="row" style={{ gap: 4 }}>
      <input type="number" value={text} step={step} min={min} max={max} disabled={disabled} style={{ width: "100%" }}
        onChange={(e) => setText(e.target.value)} onBlur={commit} onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()} />
      {suffix && <span className="small muted">{suffix}</span>}
    </span>
  );
}

/** Segmented pill tabs (role=tablist); scrolls horizontally when it does not fit. Arrow keys move between tabs. */
export function Tabs<T extends string>({ tabs, value, onChange, size }: {
  tabs: { id: T; label: ReactNode; icon?: ReactNode }[]; value: T; onChange: (t: T) => void; size?: "sm" | "md";
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = ref.current;
    const el = box?.querySelector<HTMLElement>("button.active");
    if (!box || !el || box.scrollWidth <= box.clientWidth) return;
    const b = box.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    if (r.left < b.left) box.scrollLeft -= b.left - r.left + 8;
    else if (r.right > b.right) box.scrollLeft += r.right - b.right + 8;
  }, [value]);
  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key) || !tabs.length) return;
    e.preventDefault();
    const i = Math.max(0, tabs.findIndex((t) => t.id === value));
    const n = tabs.length;
    const next = e.key === "Home" ? 0 : e.key === "End" ? n - 1 : (i + (e.key === "ArrowRight" ? 1 : -1) + n) % n;
    onChange(tabs[next].id);
    ref.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
  };
  return (
    <div ref={ref} className={cx("tabs", size === "sm" && "sm")} role="tablist" onKeyDown={onKeyDown}>
      {tabs.map((t) => (
        <button key={t.id} type="button" role="tab" aria-selected={t.id === value} tabIndex={t.id === value ? 0 : -1}
          className={t.id === value ? "active" : ""} onClick={() => onChange(t.id)}>{t.icon}{t.label}</button>
      ))}
    </div>
  );
}

/** Small radio group of pill buttons (e.g. Light / Dark / System). */
export function Segmented<T extends string>({ value, onChange, options, label }: {
  value: T; onChange: (v: T) => void; options: { id: T; label?: ReactNode; icon?: ReactNode; title?: string }[]; label: string;
}) {
  return (
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button key={o.id} type="button" role="radio" aria-checked={o.id === value} aria-label={o.label ? undefined : o.title}
          title={o.title} onClick={() => onChange(o.id)}>{o.icon}{o.label}</button>
      ))}
    </div>
  );
}

/** True when a file matches an `accept` list (".jpg,image/*,video/mp4"); drag and drop does not filter by itself. */
export function matchesAccept(file: { name: string; type: string }, accept?: string): boolean {
  const rules = (accept || "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
  if (!rules.length) return true;
  const name = file.name.toLowerCase();
  const type = (file.type || "").toLowerCase();
  return rules.some((r) => (r.startsWith(".") ? name.endsWith(r) : r.endsWith("/*") ? type.startsWith(r.slice(0, -1)) : type === r));
}

/** Drag-and-drop area that also opens the file picker (click, Enter or Space). */
export function Dropzone({ accept, multiple, onFiles, children, disabled, className }: {
  accept?: string; multiple?: boolean; onFiles: (files: File[]) => void; children?: ReactNode; disabled?: boolean; className?: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const pick = () => {
    if (!disabled) input.current?.click();
  };
  const take = (list: FileList | null) => {
    if (!list || disabled) return;
    let files = Array.from(list).filter((f) => matchesAccept(f, accept));
    if (!multiple) files = files.slice(0, 1);
    if (files.length) onFiles(files);
    else if (list.length) toast.error("That file type is not supported here");
  };
  return (
    <div role="button" tabIndex={disabled ? -1 : 0} aria-disabled={disabled || undefined}
      className={cx("dropzone", over && "over", disabled && "disabled", className)}
      onClick={(e) => e.target !== input.current && pick()}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          pick();
        }
      }}
      onDragOver={(e) => {
        e.preventDefault();
        if (!disabled) setOver(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        take(e.dataTransfer.files);
      }}>
      <input ref={input} type="file" hidden accept={accept} multiple={multiple} disabled={disabled}
        onChange={(e) => {
          take(e.target.files);
          e.target.value = "";
        }} />
      {children ?? (
        <>
          <span className="dropzone-icon"><Upload /></span>
          <b>Drop files here</b>
          <span className="small">or click to choose</span>
        </>
      )}
    </div>
  );
}

/** Copies text, falling back to a hidden textarea where the async clipboard API is unavailable (plain-http LAN). */
export async function copyText(text: string): Promise<void> {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  Object.assign(ta.style, { position: "fixed", top: "0", left: "0", opacity: "0" });
  document.body.appendChild(ta);
  ta.select();
  const ok = document.execCommand("copy");
  ta.remove();
  if (!ok) throw new Error("Copy is not available in this browser");
}

export function CopyField({ value, label }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(t);
  }, [copied]);
  return (
    <div className="copy-field">
      {label && <span className="field-label small muted">{label}</span>}
      <div className="copy-row">
        <input readOnly value={value} aria-label={label ?? "Value to copy"} onFocus={(e) => e.target.select()} />
        <button type="button" className={cx("btn sm", copied && "active")} onClick={() => copyText(value).then(() => setCopied(true)).catch(toast.error)}>
          {copied ? <><Check />Copied</> : <><Copy />Copy</>}
        </button>
      </div>
    </div>
  );
}

/** SVG markup of a QR code (dark ink on white, so phones can scan it in both themes). */
export async function qrSvg(value: string): Promise<string> {
  const mod: typeof import("qrcode") & { default?: typeof import("qrcode") } = await import("qrcode");
  const QR = mod.default ?? mod;
  return QR.toString(value, { type: "svg", margin: 1, errorCorrectionLevel: "M", color: { dark: "#1F130E", light: "#FFFFFF" } });
}

export function QrCode({ value, size = 180, label }: { value: string; size?: number; label?: string }) {
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    setFailed(false);
    qrSvg(value).then((s) => alive && setSvg(s)).catch(() => alive && setFailed(true));
    return () => {
      alive = false;
    };
  }, [value]);
  return (
    <div className="qr" style={{ width: size, height: size }} role="img" aria-label={label ?? `QR code for ${value}`}>
      {failed ? <span className="small muted">QR code unavailable</span>
        : svg ? <span dangerouslySetInnerHTML={{ __html: svg }} />
          : <Skeleton width="100%" height="100%" radius={8} />}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Layout pieces: page header, sections, stat tiles, viz cards, empty states, icon buttons
// ---------------------------------------------------------------------------------------------------------------

export interface Crumb { label: ReactNode; to?: string }

export function Crumbs({ items }: { items: Crumb[] }) {
  return (
    <nav className="crumbs" aria-label="Breadcrumb">
      {items.map((c, i) => (
        <Fragment key={i}>
          {i > 0 && <ChevronRight aria-hidden="true" />}
          {c.to && i < items.length - 1 ? <Link to={c.to}>{c.label}</Link> : <span aria-current={i === items.length - 1 ? "page" : undefined}>{c.label}</span>}
        </Fragment>
      ))}
    </nav>
  );
}

/**
 * Page title block: optional breadcrumbs, a gradient icon tile, title + subtitle and actions. Sets document.title.
 * `hero` uses the larger hero title size (--fs-3xl).
 */
export function PageHeader({ title, subtitle, icon, actions, crumbs, hero }: {
  title: ReactNode; subtitle?: ReactNode; icon?: ReactNode; actions?: ReactNode; crumbs?: Crumb[]; hero?: boolean;
}) {
  useDocumentTitle(typeof title === "string" ? title : undefined);
  return (
    <header className={cx("page-header", hero && "hero")}>
      {crumbs && crumbs.length > 0 && <Crumbs items={crumbs} />}
      <div className="page-header-row">
        {icon && <div className="page-icon" aria-hidden="true">{icon}</div>}
        <div className="page-header-title">
          <h1>{title}</h1>
          {subtitle && <p className="page-sub">{subtitle}</p>}
        </div>
        {actions && <div className="page-actions">{actions}</div>}
      </div>
    </header>
  );
}

/** A titled card section (`solid` = opaque, for dense tables and forms). */
export function Section({ title, subtitle, actions, children, solid, className, id }: {
  title?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children?: ReactNode; solid?: boolean; className?: string; id?: string;
}) {
  return (
    <section id={id} className={cx("card section", solid && "solid", className)}>
      {(title || subtitle || actions) && (
        <div className="section-head">
          <div>
            {title && <h2>{title}</h2>}
            {subtitle && <p className="section-sub">{subtitle}</p>}
          </div>
          {actions && <div className="page-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function StatTile({ label, value, unit, hint, tone = "default", icon }: {
  label: ReactNode; value: ReactNode; unit?: ReactNode; hint?: ReactNode; tone?: Tone; icon?: ReactNode;
}) {
  return (
    <div className={cx("stat", tone !== "default" && tone)}>
      <div className="stat-head">
        {icon && <span className="stat-icon" aria-hidden="true">{icon}</span>}
        <span>{label}</span>
      </div>
      <div className="stat-value">{value}{unit !== undefined && unit !== null && <span className="stat-unit">{unit}</span>}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  );
}

/** Media / canvas card (radius lg, clipped) with HUD slots in the four corners. */
export function VizCard({ height, className, children, hud, style }: {
  height?: number | string; className?: string; children?: ReactNode; hud?: { tl?: ReactNode; tr?: ReactNode; bl?: ReactNode; br?: ReactNode }; style?: CSSProperties;
}) {
  return (
    <div className={cx("viz", className)} style={{ height, ...style }}>
      {children}
      {hud?.tl && <div className="hud-tl">{hud.tl}</div>}
      {hud?.tr && <div className="hud-tr">{hud.tr}</div>}
      {hud?.bl && <div className="hud-bl">{hud.bl}</div>}
      {hud?.br && <div className="hud-br">{hud.br}</div>}
    </div>
  );
}

export type EmptyArtKind = "orbi" | "camera" | "photos" | "twin" | "chart" | "live" | "lab";

const EMPTY_ART: Record<Exclude<EmptyArtKind, "orbi">, { icon: LucideIcon; tone: string }> = {
  camera: { icon: Cctv, tone: "holo" },
  photos: { icon: Images, tone: "" },
  twin: { icon: Box, tone: "holo" },
  chart: { icon: ChartColumn, tone: "" },
  live: { icon: Radio, tone: "mint" },
  lab: { icon: FlaskConical, tone: "holo" },
};

/** Illustration for empty states: Orbi, or a glass icon tile on a soft blob with an orbit. */
export function EmptyArt({ kind }: { kind: EmptyArtKind }) {
  if (kind === "orbi") return <Orbi mood="idle" size={104} />;
  const { icon: Icon, tone } = EMPTY_ART[kind] ?? EMPTY_ART.twin;
  return (
    <div className={cx("empty-art", tone)} aria-hidden="true">
      <span className="empty-art-blob" />
      <span className="empty-art-orbit" />
      <span className="empty-art-icon"><Icon /></span>
      <span className="empty-art-spark s1" />
      <span className="empty-art-spark s2" />
    </div>
  );
}

/** Designed empty state. `art` is a built-in illustration name or any node (e.g. `<Orbi mood="sad" />`). */
export function EmptyState({ art = "orbi", title, children, actions }: {
  art?: EmptyArtKind | ReactNode; title: ReactNode; children?: ReactNode; actions?: ReactNode;
}) {
  return (
    <div className="empty-state">
      {typeof art === "string" ? <EmptyArt kind={art as EmptyArtKind} /> : art}
      <h3>{title}</h3>
      {children && <div className="empty-state-body">{children}</div>}
      {actions && <div className="empty-state-actions">{actions}</div>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

/**
 * Round icon-only button; `label` becomes the accessible name and tooltip. Other button attributes (aria-*,
 * onClick, disabled…) are passed through, so it also works as a Popover trigger.
 */
export function IconButton({ icon, label, variant = "default", size = "md", active, type = "button", className, title, ...rest }: {
  icon: ReactNode; label: string; onClick?: (e: ReactMouseEvent<HTMLButtonElement>) => void;
  variant?: "default" | "ghost" | "primary" | "holo" | "danger"; size?: "sm" | "md" | "lg";
  disabled?: boolean; active?: boolean; type?: "button" | "submit"; className?: string;
} & Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children" | "type">) {
  return (
    <button {...rest} type={type} className={cx("btn icon", variant !== "default" && variant, size !== "md" && size, active && "active", className)}
      aria-label={label} title={title ?? label}>
      {icon}
    </button>
  );
}
