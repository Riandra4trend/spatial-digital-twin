/** Sunset and holo confetti colours. */
export const CONFETTI_COLORS = ["#FF9A4D", "#FF6A4A", "#FF5E8A", "#FFC46B", "#6E54F5", "#3BA7F5"];

const DURATION_MS = 950;
const COUNT = 84;

interface Particle {
  x: number;
  y: number;
  vx: number;
  vy: number;
  rot: number;
  vr: number;
  size: number;
  color: string;
  round: boolean;
}

export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * A short confetti burst (about 900 ms) in sunset and holo colours, from `origin` (viewport px; default: upper
 * middle of the screen). Use it for moments worth celebrating: twin ready, camera live, sample loaded.
 * Does nothing under reduced motion or without a DOM.
 */
export function celebrate(origin?: { x: number; y: number }): void {
  if (typeof window === "undefined" || typeof document === "undefined" || prefersReducedMotion()) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const canvas = document.createElement("canvas");
  canvas.setAttribute("aria-hidden", "true");
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  Object.assign(canvas.style, { position: "fixed", inset: "0", width: `${w}px`, height: `${h}px`, pointerEvents: "none", zIndex: "200" });
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  document.body.appendChild(canvas);
  ctx.scale(dpr, dpr);

  const ox = origin?.x ?? w / 2;
  const oy = origin?.y ?? h * 0.32;
  const parts: Particle[] = Array.from({ length: COUNT }, (_, i) => {
    const angle = -Math.PI / 2 + (Math.random() - 0.5) * Math.PI * 1.25; // mostly upwards
    const speed = 5 + Math.random() * 9;
    return {
      x: ox,
      y: oy,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed - 2,
      rot: Math.random() * Math.PI,
      vr: (Math.random() - 0.5) * 0.4,
      size: 5 + Math.random() * 6,
      color: CONFETTI_COLORS[i % CONFETTI_COLORS.length],
      round: Math.random() < 0.35,
    };
  });

  const start = performance.now();
  let last = start;
  const frame = (now: number) => {
    const t = now - start;
    const k = Math.min(3, (now - last) / 16.67); // frame-rate independent steps
    last = now;
    ctx.clearRect(0, 0, w, h);
    ctx.globalAlpha = t > DURATION_MS - 280 ? Math.max(0, (DURATION_MS - t) / 280) : 1;
    for (const p of parts) {
      p.vy += 0.32 * k;
      p.vx *= Math.pow(0.985, k);
      p.x += p.vx * k;
      p.y += p.vy * k;
      p.rot += p.vr * k;
      ctx.save();
      ctx.translate(p.x, p.y);
      ctx.rotate(p.rot);
      ctx.fillStyle = p.color;
      if (p.round) {
        ctx.beginPath();
        ctx.arc(0, 0, p.size / 2.4, 0, Math.PI * 2);
        ctx.fill();
      } else {
        ctx.fillRect(-p.size / 2, -p.size / 4, p.size, p.size / 2);
      }
      ctx.restore();
    }
    if (t < DURATION_MS) requestAnimationFrame(frame);
    else canvas.remove();
  };
  requestAnimationFrame(frame);
}
