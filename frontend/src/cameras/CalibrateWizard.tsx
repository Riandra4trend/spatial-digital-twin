import { Camera as CameraIcon, Check, ImageUp, RotateCcw, ScanEye, Sparkles, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { Link } from "react-router-dom";

import { camerasApi, type CameraFull, type StillInfo } from "../api/cameras";
import { waitForJob } from "../api/client";
import type { Layout, Vec2 } from "../api/types";
import { celebrate } from "../components/celebrate";
import { Chip, Dropzone, EmptyState, ErrorBox, errorText, Modal, Progress, Skeleton } from "../components/ui";
import { useLibraryIndex } from "../lib/hooks";
import { PlanCanvas, type PlanCamera } from "../plan/PlanCanvas";
import { layoutBounds, toScreen, toWorld, type View } from "../plan/planMath";
import { toast } from "../store/toast";
import { coverageFromHomography, estimateCameraPose, fitCalibration, fitFeedback } from "./geometry";
import { cameraPosition } from "./model";

interface Pair { img?: Vec2; floor?: Vec2 }

/** Pin colours, in order (the same number has the same colour in the picture and on the plan). */
export const PIN_COLORS = ["#FF7A45", "#6E54F5", "#0E9A80", "#FF4FA3", "#3BA7F5", "#F5A524", "#D83A48", "#22B796"];
const pinColor = (i: number) => PIN_COLORS[i % PIN_COLORS.length];
const MAX_PAIRS = 50;
const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

/** The stored manual calibration as point pairs, image points scaled to a still of `w`×`h`. */
function initialPairs(cam: CameraFull, w: number, h: number): Pair[] {
  const c = cam.calibration;
  if (!c?.image_points?.length || !c.floor_points?.length) return [];
  const src = c.image_size ?? cam.image_size ?? [w, h];
  const kx = w / (src[0] || w), ky = h / (src[1] || h);
  return c.image_points.slice(0, c.floor_points.length).map((p, i) => ({ img: [p[0] * kx, p[1] * ky] as Vec2, floor: c.floor_points![i] }));
}

/** Click and drag numbered pins on the camera picture. Arrow keys nudge the selected pin, Delete removes its pair. */
function CalibImage({ still, pairs, sel, errors, onAdd, onMove, onSelect, onRemove }: {
  still: StillInfo; pairs: Pair[]; sel: number | null; errors: (number | null)[];
  onAdd: (p: Vec2) => void; onMove: (i: number, p: Vec2) => void; onSelect: (i: number) => void; onRemove: (i: number) => void;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const down = useRef<{ x: number; y: number } | null>(null);
  const dragging = useRef<number | null>(null);
  const w = still.width, h = still.height;
  const r = Math.max(w, h) / 58;
  const toImage = (e: { clientX: number; clientY: number }): Vec2 => {
    const el = svg.current;
    const m = el?.getScreenCTM();
    if (!el || !m) return [0, 0];
    const pt = el.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    const p = pt.matrixTransform(m.inverse());
    return [Math.min(w, Math.max(0, p.x)), Math.min(h, Math.max(0, p.y))];
  };
  const onKey = (e: KeyboardEvent<SVGSVGElement>) => {
    if (sel === null || !pairs[sel]?.img) return;
    const step = e.shiftKey ? 10 : 1;
    const d: Record<string, Vec2> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    if (d[e.key]) {
      e.preventDefault();
      const [x, y] = pairs[sel].img!;
      onMove(sel, [Math.min(w, Math.max(0, x + d[e.key][0])), Math.min(h, Math.max(0, y + d[e.key][1]))]);
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      onRemove(sel);
    }
  };
  return (
    <svg ref={svg} className="calib-img" viewBox={`0 0 ${w} ${h}`} tabIndex={0} role="application"
      aria-label="Camera picture: click a spot on the floor to place the next point"
      onKeyDown={onKey}
      onPointerDown={(e) => {
        if (e.button === 0) down.current = { x: e.clientX, y: e.clientY };
      }}
      onPointerUp={(e) => {
        const d = down.current;
        down.current = null;
        if (d && Math.hypot(e.clientX - d.x, e.clientY - d.y) < 6) onAdd(toImage(e));
      }}>
      <image href={still.url} width={w} height={h} preserveAspectRatio="none" />
      {pairs.map((p, i) => p.img && (
        <g key={i} className={cx("pin", sel === i && "sel", !p.floor && "half")} transform={`translate(${p.img[0]} ${p.img[1]})`}
          style={{ ["--pin" as string]: pinColor(i) }}
          onPointerDown={(e: ReactPointerEvent<SVGGElement>) => {
            e.stopPropagation();
            e.currentTarget.setPointerCapture(e.pointerId);
            dragging.current = i;
            onSelect(i);
          }}
          onPointerMove={(e) => {
            if (dragging.current === i) onMove(i, toImage(e));
          }}
          onPointerUp={(e) => {
            e.stopPropagation();
            dragging.current = null;
          }}>
          <title>{`Point ${i + 1}${errors[i] !== null && errors[i] !== undefined ? ` · ${Math.round(errors[i]! * 100)} cm off` : ""}`}</title>
          <line className="pin-tick" x1={0} y1={-r * 0.35} x2={0} y2={r * 0.35} strokeWidth={r * 0.12} />
          <line className="pin-tick" x1={-r * 0.35} y1={0} x2={r * 0.35} y2={0} strokeWidth={r * 0.12} />
          <circle r={r} className="pin-ring" strokeWidth={r * 0.2} />
          <g transform={`translate(${r * 1.05} ${-r * 1.05})`}>
            <circle r={r * 0.78} className="pin-badge" />
            <text className="pin-num" fontSize={r * 0.95} textAnchor="middle" dy={r * 0.33}>{i + 1}</text>
          </g>
        </g>
      ))}
    </svg>
  );
}

/** The same numbered pins on the plan (screen-sized), draggable without panning the plan. */
function FloorPins({ view, pairs, sel, onMove, onSelect }: {
  view: View; pairs: Pair[]; sel: number | null; onMove: (i: number, p: Vec2) => void; onSelect: (i: number) => void;
}) {
  const dragging = useRef<number | null>(null);
  return (
    <g className="floor-pins">
      {pairs.map((p, i) => {
        if (!p.floor) return null;
        const [sx, sy] = toScreen(view, p.floor);
        return (
          <g key={i} className={cx("pin", sel === i && "sel", !p.img && "half")} transform={`translate(${sx} ${sy})`}
            style={{ ["--pin" as string]: pinColor(i) }}
            onPointerDown={(e: ReactPointerEvent<SVGGElement>) => {
              e.stopPropagation();
              e.currentTarget.setPointerCapture(e.pointerId);
              dragging.current = i;
              onSelect(i);
            }}
            onPointerMove={(e) => {
              if (dragging.current !== i) return;
              e.stopPropagation();
              const box = e.currentTarget.ownerSVGElement?.getBoundingClientRect();
              if (box) onMove(i, toWorld(view, e.clientX - box.left, e.clientY - box.top));
            }}
            onPointerUp={(e) => {
              e.stopPropagation();
              dragging.current = null;
            }}>
            <title>{`Point ${i + 1} on the plan`}</title>
            <circle r={10} className="pin-ring" strokeWidth={2.5} />
            <circle r={2.2} className="pin-dot" />
            <g transform="translate(11 -11)">
              <circle r={8} className="pin-badge" />
              <text className="pin-num" fontSize={10} textAnchor="middle" dy={3.5}>{i + 1}</text>
            </g>
          </g>
        );
      })}
    </g>
  );
}

/**
 * Calibrate one camera: a people-free picture on the left, the plan on the right; click at least 4 matching floor
 * spots on both (numbered, draggable pins in matching colours). The fit is graded live like the server will grade it,
 * and the camera's view is previewed on the plan. "Auto (AI)" runs the automatic calibration for URL and video cameras.
 */
export function CalibrateWizard({ camera, layout, queue, onClose, onDone }: {
  camera: CameraFull;
  layout: Layout | null;
  queue?: { index: number; total: number };
  onClose: () => void;
  onDone: (camera: CameraFull) => void;
}) {
  const lib = useLibraryIndex();
  const [still, setStill] = useState<StillInfo | null>(null);
  const [stillLoading, setStillLoading] = useState(true);
  const [stillBusy, setStillBusy] = useState<null | "capture" | "upload" | "preview">(null);
  const [stillError, setStillError] = useState<unknown>(null);
  const [pairs, setPairs] = useState<Pair[]>([]);
  const [sel, setSel] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [auto, setAuto] = useState<{ progress: number; message: string | null } | null>(null);
  const [autoError, setAutoError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);

  // The page re-polls cameras every few seconds (new objects): key everything on the id, read the rest from a ref.
  const cameraRef = useRef(camera);
  cameraRef.current = camera;
  const applyStill = useCallback((next: StillInfo, prev: StillInfo | null) => {
    setStill(next);
    if (prev && (prev.width !== next.width || prev.height !== next.height)) {
      const kx = next.width / prev.width, ky = next.height / prev.height;
      setPairs((ps) => ps.map((p) => (p.img ? { ...p, img: [p.img[0] * kx, p.img[1] * ky] as Vec2 } : p)));
    } else if (!prev) {
      setPairs((ps) => (ps.length ? ps : initialPairs(cameraRef.current, next.width, next.height)));
    }
  }, []);

  useEffect(() => {
    let alive = true;
    camerasApi.still(camera.id)
      .then((s) => {
        if (alive && s) applyStill(s, null);
      })
      .catch((e) => alive && setStillError(e))
      .finally(() => alive && setStillLoading(false));
    return () => {
      alive = false;
    };
  }, [camera.id, applyStill]);

  const getStill = async (how: "capture" | "upload" | "preview", file?: Blob) => {
    setStillBusy(how);
    setStillError(null);
    try {
      let next: StillInfo;
      if (how === "capture") next = await camerasApi.captureStill(camera.id);
      else if (how === "upload") next = await camerasApi.uploadStill(camera.id, file!, (file as File).name || "still.jpg");
      else {
        const info = await camerasApi.stream(camera.id);
        const res = await fetch(info.snapshot_url, { cache: "no-store" });
        if (!res.ok) throw new Error("There is no live picture yet — wait until the camera is live, or upload a photo.");
        next = await camerasApi.uploadStill(camera.id, await res.blob(), "preview.jpg");
      }
      applyStill(next, still);
    } catch (e) {
      setStillError(e);
    } finally {
      setStillBusy(null);
    }
  };

  const complete = useMemo(() => pairs.map((p, i) => ({ ...p, i })).filter((p) => p.img && p.floor), [pairs]);
  const fit = useMemo(() => fitCalibration(complete.map((p) => p.img!), complete.map((p) => p.floor!)), [complete]);
  const feedback = fitFeedback(fit);
  const errorsByPair = useMemo(() => {
    const out: (number | null)[] = pairs.map(() => null);
    complete.forEach((p, k) => {
      out[p.i] = fit.errors[k] ?? null;
    });
    return out;
  }, [pairs, complete, fit]);
  const outlierPairs = useMemo(() => new Set(fit.outliers.map((k) => complete[k]?.i)), [fit, complete]);
  const bounds = useMemo(() => (layout ? layoutBounds(layout) : null), [layout]);
  const preview: PlanCamera = useMemo(() => {
    if (fit.H && still && fit.quality !== "invalid") {
      const coverage = coverageFromHomography(fit.H, still.width, still.height, { bounds: bounds ? [bounds[0] - 1, bounds[1] - 1, bounds[2] + 1, bounds[3] + 1] : null });
      return { id: camera.id, name: camera.name, coverage, position: estimateCameraPose(fit.H, still.width, still.height)?.position ?? null, active: true };
    }
    return { id: camera.id, name: camera.name, coverage: camera.coverage ?? null, position: cameraPosition(camera), active: true };
  }, [fit, still, bounds, camera]);

  const addImage = (p: Vec2) => {
    if (pairs.length >= MAX_PAIRS && pairs.every((x) => x.img)) return;
    const i = pairs.findIndex((x) => !x.img);
    if (i >= 0) {
      setPairs(pairs.map((x, k) => (k === i ? { ...x, img: p } : x)));
      setSel(i);
    } else {
      setPairs([...pairs, { img: p }]);
      setSel(pairs.length);
    }
  };
  const addFloor = (p: Vec2) => {
    if (pairs.length >= MAX_PAIRS && pairs.every((x) => x.floor)) return;
    const i = pairs.findIndex((x) => !x.floor);
    if (i >= 0) {
      setPairs(pairs.map((x, k) => (k === i ? { ...x, floor: p } : x)));
      setSel(i);
    } else {
      setPairs([...pairs, { floor: p }]);
      setSel(pairs.length);
    }
  };
  const moveImage = (i: number, p: Vec2) => setPairs((ps) => ps.map((x, k) => (k === i ? { ...x, img: p } : x)));
  const moveFloor = (i: number, p: Vec2) => setPairs((ps) => ps.map((x, k) => (k === i ? { ...x, floor: p } : x)));
  const remove = (i: number) => {
    setPairs((ps) => ps.filter((_, k) => k !== i));
    setSel(null);
  };

  const pendingFloor = pairs.findIndex((p) => p.img && !p.floor);
  const pendingImage = pairs.findIndex((p) => p.floor && !p.img);
  const guide = !still ? "Start with a picture from this camera — an empty room works best."
    : pendingFloor >= 0 ? <>Point {pendingFloor + 1}: now click <b>the same spot on the plan</b>.</>
      : pendingImage >= 0 ? <>Point {pendingImage + 1}: now click <b>the same spot in the camera picture</b>.</>
        : complete.length < 4 ? <>Click a spot on the <b>floor</b> in the picture — a tile corner, the foot of a wall, a table leg ({complete.length}/4).</>
          : "Looking good! Drag any pin to fine-tune, add a few more points to check the fit, then save.";

  const save = async () => {
    if (!still || complete.length < 4) return;
    setSaving(true);
    try {
      const updated = await camerasApi.calibrateManual(camera.id, {
        image_points: complete.map((p) => p.img!), floor_points: complete.map((p) => p.floor!), image_size: [still.width, still.height],
      });
      const q = updated.calibration?.quality;
      const rms = updated.calibration?.rms_error_m;
      const how = q === "good" ? "great fit" : q === "fair" ? "OK fit" : "rough fit";
      const text = `${camera.name} calibrated · ${how}${typeof rms === "number" ? ` (${Math.max(1, Math.round(rms * 100))} cm)` : ""}`;
      if (q === "poor") toast.info(`${text} — move or add points to improve it`);
      else toast.success(text);
      if (q === "good") celebrate();
      onDone(updated);
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  };

  const runAuto = async () => {
    setAutoError(null);
    setAuto({ progress: 0, message: "Starting…" });
    abort.current = new AbortController();
    try {
      const { job_id } = await camerasApi.calibrateAuto(camera.id);
      const job = await waitForJob(job_id, (p, m) => setAuto({ progress: p, message: m }), abort.current.signal);
      const cam = await camerasApi.get(camera.id);
      if (job.status === "done" && cam.calibration?.homography && cam.status !== "calibration_failed") {
        const score = cam.calibration.registration_score;
        const match = typeof score === "number" ? ` (match ${Math.round(score * 100)}%)` : "";
        if (cam.status === "calibration_poor" || cam.calibration.quality === "poor") {
          toast.info(`${camera.name}: the automatic calibration matched the plan poorly${match} — check its view on the plan, or calibrate with points`);
        } else {
          toast.success(`${camera.name} calibrated automatically${match}`);
          celebrate();
        }
        onDone(cam);
        return;
      }
      const c = cam.calibration;
      setAutoError(c?.auto_error ? `${c.auto_error}${c.hint ? ` — ${c.hint}` : ""}` : job.error || "Automatic calibration did not finish.");
    } catch (e) {
      if ((e as Error).name !== "AbortError") setAutoError(errorText(e));
    } finally {
      setAuto(null);
    }
  };

  const canCapture = camera.source === "rtsp" || (camera.source === "file" && !!camera.stream?.has_file);
  const canPreview = camera.source !== "prd1" && camera.stream?.state === "running";
  const canAuto = canCapture;
  const busy = saving || !!auto;

  const picker = (
    <div className="still-pick">
      {canCapture && (
        <button type="button" className="still-opt" disabled={!!stillBusy} onClick={() => getStill("capture")}>
          {stillBusy === "capture" ? <span className="spin" /> : <ScanEye />}
          <b>Capture from the stream</b>
          <span className="small muted">{stillBusy === "capture" ? "Watching for ~8 s so people fade out…" : "A people-free picture from ~15 frames"}</span>
        </button>
      )}
      {canPreview && (
        <button type="button" className="still-opt" disabled={!!stillBusy} onClick={() => getStill("preview")}>
          {stillBusy === "preview" ? <span className="spin" /> : <CameraIcon />}
          <b>Use the live preview</b>
          <span className="small muted">Grab what the camera sees right now</span>
        </button>
      )}
      <Dropzone accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" disabled={!!stillBusy} className="still-drop"
        onFiles={(f) => f[0] && getStill("upload", f[0])}>
        {stillBusy === "upload" ? <span className="spin" /> : <ImageUp />}
        <b>Upload a photo</b>
        <span className="small">taken from where the camera hangs</span>
      </Dropzone>
    </div>
  );

  const title = <>Calibrate “{camera.name}”{queue && queue.total > 1 && <span className="calib-queue"> · {queue.index + 1} of {queue.total}</span>}</>;
  return (
    <Modal title={title} size="lg" onClose={onClose} footer={
      <div className="wiz-foot">
        {canAuto && (
          <button type="button" className="btn holo" disabled={busy} onClick={runAuto} title="Estimate the floor from the camera picture and match it to the twin">
            {auto ? <span className="spin" /> : <Sparkles />}Auto (AI)
          </button>
        )}
        <span className="spacer" />
        <button type="button" className="btn" onClick={onClose}>{queue && queue.index + 1 < queue.total ? "Skip" : "Cancel"}</button>
        <button type="button" className="btn primary" disabled={busy || !still || complete.length < 4 || fit.quality === "invalid"} onClick={save}>
          {saving ? <span className="spin" /> : null}Save calibration{complete.length >= 4 ? ` (${complete.length} points)` : ""}
        </button>
      </div>
    }>
      <div className="calib">
        <p className="calib-guide" aria-live="polite">{guide}</p>
        {auto && <Progress value={auto.progress} shimmer label={auto.message || "Calibrating automatically…"} />}
        {autoError && <ErrorBox error={autoError} />}
        <div className="calib-split">
          <section className="calib-pane">
            <header className="calib-head"><span className="calib-step">1</span>Camera picture</header>
            <div className={cx("calib-stage", !still && "empty")}>
              {stillLoading ? <Skeleton height="100%" radius={14} />
                : still ? <CalibImage still={still} pairs={pairs} sel={sel} errors={errorsByPair} onAdd={addImage} onMove={moveImage} onSelect={setSel} onRemove={remove} />
                  : picker}
            </div>
            {still && (
              <details className="calib-change small">
                <summary>Use a different picture</summary>
                {picker}
              </details>
            )}
            {stillError ? <ErrorBox error={stillError} /> : null}
          </section>
          <section className="calib-pane">
            <header className="calib-head"><span className="calib-step">2</span>Same spots on the plan</header>
            <div className="calib-stage plan">
              {layout ? (
                <PlanCanvas layout={layout} library={lib.data} showLabels onPickPoint={addFloor} cameras={[preview]}
                  overlay={(v) => <FloorPins view={v} pairs={pairs} sel={sel} onMove={moveFloor} onSelect={setSel} />} />
              ) : (
                <EmptyState art="twin" title="No published plan yet"
                  actions={<Link className="btn sm" to={`/spaces/${camera.space_id}`}>Open the overview</Link>}>
                  Calibration matches the camera to the plan of the published twin.
                </EmptyState>
              )}
            </div>
          </section>
        </div>
        <div className="calib-status">
          <Chip tone={feedback.tone === "default" ? undefined : feedback.tone}>{feedback.text}</Chip>
          {fit.outliers.length > 0 && (
            <Chip tone="warn">Point {fit.outliers.map((k) => complete[k].i + 1).join(", ")} doesn’t match — drag or remove it</Chip>
          )}
          <div className="calib-pairs" aria-label="Point pairs">
            {pairs.map((p, i) => (
              <button key={i} type="button" className={cx("pair-chip", sel === i && "sel", (!p.img || !p.floor) && "half", outlierPairs.has(i) && "outlier")}
                style={{ ["--pin" as string]: pinColor(i) }} onClick={() => setSel(sel === i ? null : i)}
                title={!p.img ? "Needs a spot in the picture" : !p.floor ? "Needs a spot on the plan" : "Select to remove or nudge"}>
                <span className="pair-dot">{i + 1}</span>
                {!p.img ? "picture?" : !p.floor ? "plan?" : errorsByPair[i] !== null && fit.pairs > 4 ? `${Math.round(errorsByPair[i]! * 100)} cm` : <Check aria-label="matched" />}
              </button>
            ))}
          </div>
          <span className="spacer" />
          {sel !== null && pairs[sel] && <button type="button" className="btn sm ghost" onClick={() => remove(sel)}><Trash2 />Remove point {sel + 1}</button>}
          {pairs.length > 0 && <button type="button" className="btn sm ghost" onClick={() => { setPairs([]); setSel(null); }}><RotateCcw />Start over</button>}
        </div>
      </div>
    </Modal>
  );
}
