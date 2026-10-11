import {
  ArrowLeft,
  Box,
  Check,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  Cloud,
  Download,
  FileText,
  Footprints,
  Image,
  Layers as LayersIcon,
  Lock,
  Magnet,
  Map as MapIcon,
  PanelTop,
  PenTool,
  Redo2,
  Rotate3d,
  Route,
  Ruler,
  Save,
  Send,
  Sparkles,
  SquareDashed,
  TriangleAlert,
  Undo2,
  Users,
  type LucideIcon,
} from "lucide-react";
import { useRef, type KeyboardEvent, type ReactNode, type RefObject } from "react";
import { Link } from "react-router-dom";

import { api, download } from "../api/client";
import type { Evaluation, Option, Space } from "../api/types";
import { Popover, Segmented } from "../components/ui";
import { useEditor, type Split, type ViewMode } from "../store/editor";
import { toast } from "../store/toast";
import type { ViewerHandle } from "../viewer/Viewer3D";
import { availableLayers, issueSummary, TOOLS, type LayerAvailability, type LayerKey } from "./editorModel";
import { Tip, TipText } from "./Tooltip";

const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

// ------------------------------------------------------------------------------------------- radio groups

interface SegOption<T extends string> {
  id: T;
  /** Accessible name; also the visible text unless `icon` is given without `text`. */
  label: string;
  icon?: ReactNode;
  text?: string;
  tip: ReactNode;
  keys?: string;
}

/**
 * A segmented radio group whose buttons carry rich tooltips (Tip). Arrow keys move the selection like native
 * radio buttons; only the checked button is in the tab order.
 */
function SegTips<T extends string>({ label, value, onChange, options, className }: {
  label: string; value: T | null; onChange: (v: T) => void; options: SegOption<T>[]; className?: string;
}) {
  const group = useRef<HTMLDivElement>(null);
  const current = Math.max(0, options.findIndex((o) => o.id === value));
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = (current + step + options.length) % options.length;
    onChange(options[next].id);
    group.current?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[next]?.focus();
  };
  return (
    <div ref={group} className={cx("segmented ed-seg", className)} role="radiogroup" aria-label={label} onKeyDown={onKeyDown}>
      {options.map((o, i) => (
        <Tip key={o.id} content={o.tip}>
          <button type="button" role="radio" aria-checked={o.id === value} tabIndex={i === current ? 0 : -1}
            aria-label={o.text ? undefined : o.label} aria-keyshortcuts={o.keys || undefined}
            className={o.text ? undefined : "icon-only"} onClick={() => onChange(o.id)}>
            {o.icon}{o.text}
          </button>
        </Tip>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------------------------------- groups

function TitleGroup({ space, option, version, dirty }: { space: Space; option: Option; version: number; dirty: boolean }) {
  return (
    <div className="ed-group ed-title">
      <Tip content={<TipText title={`Back to ${space.name}`} />}>
        <Link to={`/spaces/${space.id}`} className="btn icon ghost sm" aria-label={`Back to ${space.name}`}><ArrowLeft /></Link>
      </Tip>
      <div className="ed-name">
        <b title={option.name}>{option.name}</b>
        <Tip content={<TipText title={`Version ${version}`} hint={dirty ? "You have changes that are not saved yet" : "Everything is saved"} />}>
          <span className="ed-ver" tabIndex={0}>
            v{version}
            {dirty && <span className="ed-dirty" role="status" aria-label="Unsaved changes" />}
          </span>
        </Tip>
      </div>
      {option.status === "approved" && <span className="chip ok ed-locked"><Lock />Approved</span>}
    </div>
  );
}

function ToolPicker() {
  const tool = useEditor((s) => s.tool);
  const setTool = useEditor((s) => s.setTool);
  const split = useEditor((s) => s.split);
  const setSplit = useEditor((s) => s.setSplit);
  const options: SegOption<(typeof TOOLS)[number]["id"]>[] = TOOLS.map((t) => {
    const Icon = t.icon;
    return { id: t.id, label: t.label, icon: <Icon />, keys: t.key || undefined, tip: <TipText title={t.label} hint={t.hint} keys={t.key || undefined} /> };
  });
  return (
    <SegTips label="Drawing tools" className="ed-tools" value={TOOLS.some((t) => t.id === tool) ? tool : null}
      onChange={(t) => {
        setTool(t);
        // the drawing tools work on the plan: bring it back when only the 3D view is showing
        if (t !== "select" && split === "3d") setSplit("split");
      }}
      options={options} />
  );
}

function HistoryButtons() {
  const canUndo = useEditor((s) => s.undoStack.length > 0);
  const canRedo = useEditor((s) => s.redoStack.length > 0);
  const undo = useEditor((s) => s.undo);
  const redo = useEditor((s) => s.redo);
  return (
    <div className="ed-group">
      <Tip content={<TipText title="Undo" keys={["Ctrl", "Z"]} />}>
        <button type="button" className="btn icon ghost sm" aria-label="Undo" aria-keyshortcuts="Control+Z" disabled={!canUndo} onClick={undo}><Undo2 /></button>
      </Tip>
      <Tip content={<TipText title="Redo" keys={["Ctrl", "Y"]} />}>
        <button type="button" className="btn icon ghost sm" aria-label="Redo" aria-keyshortcuts="Control+Y" disabled={!canRedo} onClick={redo}><Redo2 /></button>
      </Tip>
    </div>
  );
}

const SPLIT_OPTIONS: SegOption<Split>[] = [
  { id: "2d", label: "Plan only", text: "2D", tip: <TipText title="Plan only" hint="The 2D floor plan, full size" /> },
  { id: "split", label: "Plan and 3D", text: "Split", tip: <TipText title="Split view" hint="Plan and 3D side by side, in sync" /> },
  { id: "3d", label: "3D only", text: "3D", tip: <TipText title="3D only" hint="The 3D model, full size" /> },
];

const CAMERA_MODES: { id: ViewMode; label: string; hint: string; icon: LucideIcon }[] = [
  { id: "orbit", label: "Orbit", hint: "Drag to turn around the room, scroll to zoom", icon: Rotate3d },
  { id: "plan", label: "Top-down", hint: "Look straight down at the floor", icon: MapIcon },
  { id: "walk", label: "Walk through", hint: "Click the view, then walk with W A S D", icon: Footprints },
];

function CameraMenu() {
  const view = useEditor((s) => s.view);
  const setView = useEditor((s) => s.setView);
  const cur = CAMERA_MODES.find((m) => m.id === view) ?? CAMERA_MODES[0];
  const Icon = cur.icon;
  return (
    <Tip content={<TipText title={`3D camera: ${cur.label}`} hint="Orbit, look from the top or walk through" />}>
      <Popover role="menu" label="3D camera" align="start" trigger={
        <button type="button" className="btn sm ed-iconmenu" aria-label={`3D camera: ${cur.label}`}><Icon /><ChevronDown className="ed-chev" /></button>
      }>
        {(close) => (
          <div className="menu ed-cam-menu">
            <div className="menu-label">3D camera</div>
            {CAMERA_MODES.map((m) => {
              const MIcon = m.icon;
              return (
                <button key={m.id} type="button" role="menuitemradio" aria-checked={m.id === view} className="menu-item"
                  onClick={() => { setView(m.id); close(); }}>
                  <MIcon />
                  <span className="grow menu-two"><b>{m.label}</b><span>{m.hint}</span></span>
                  {m.id === view && <Check className="menu-check" />}
                </button>
              );
            })}
          </div>
        )}
      </Popover>
    </Tip>
  );
}

function ViewPicker() {
  const split = useEditor((s) => s.split);
  const setSplit = useEditor((s) => s.setSplit);
  return (
    <div className="ed-group">
      <SegTips label="View" value={split} onChange={setSplit} options={SPLIT_OPTIONS} />
      {split !== "2d" && <CameraMenu />}
    </div>
  );
}

const LAYER_ICON: Record<LayerKey, LucideIcon> = {
  clean: Box, photoreal: Sparkles, points: Cloud, underlay: Image, zones: SquareDashed, measurements: Ruler,
  violations: TriangleAlert, routes: Route, ceiling: PanelTop, plan: MapIcon, heatmap: Sparkles,
};

function LayersMenu({ available }: { available: LayerAvailability }) {
  const layers = useEditor((s) => s.layers);
  const toggleLayer = useEditor((s) => s.toggleLayer);
  const defs = availableLayers(available);
  return (
    <Tip content={<TipText title="Layers" hint="Choose what the plan and the 3D view show" />}>
    <Popover role="menu" label="Layers" align="start" trigger={
      <button type="button" className="btn sm ed-iconmenu" aria-label="Layers"><LayersIcon /><ChevronDown className="ed-chev" /></button>
    }>
      <div className="menu ed-layer-menu">
        <div className="menu-label">Show in the views</div>
        {defs.map((d) => {
          const Icon = LAYER_ICON[d.key];
          const on = !!layers[d.key];
          return (
            <button key={d.key} type="button" role="menuitemcheckbox" aria-checked={on} className="menu-item" onClick={() => toggleLayer(d.key)}>
              <Icon />{d.label}<span className="ed-switch" aria-hidden="true" />
            </button>
          );
        })}
        {(!available.splat || !available.points) && (
          <p className="menu-note">Photoreal and point-cloud layers appear for twins made from a scan.</p>
        )}
      </div>
    </Popover>
    </Tip>
  );
}

const GRID_STEPS = [0.01, 0.05, 0.1, 0.25, 0.5];
const ANGLE_STEPS = [5, 15, 45, 90];
const cm = (m: number) => `${Math.round(m * 100)} cm`;

function SnapMenu() {
  const snapOn = useEditor((s) => s.snapOn);
  const snapGrid = useEditor((s) => s.snapGrid);
  const snapAngle = useEditor((s) => s.snapAngleDeg);
  const setSnap = useEditor((s) => s.setSnap);
  return (
    <Tip content={<TipText title={snapOn ? `Snapping to a ${cm(snapGrid)} grid` : "Snapping is off"} hint="Grid step and rotation steps" />}>
    <Popover role="dialog" label="Snapping" align="start" className="pad ed-snap" trigger={
      <button type="button" className={cx("btn sm ed-snap-btn", snapOn && "active")} aria-label={`Snapping: ${snapOn ? `${cm(snapGrid)} grid` : "off"}`}>
        <Magnet /><span className="mono">{snapOn ? cm(snapGrid) : "Off"}</span><ChevronDown className="ed-chev" />
      </button>
    }>
      <label className="ed-switch-row">
        <span className="grow"><b>Snap to grid</b><span className="small muted">Moves, sizes and walls jump to the grid</span></span>
        <input type="checkbox" role="switch" className="ed-toggle" checked={snapOn} onChange={(e) => setSnap(undefined, undefined, e.target.checked)} />
      </label>
      <div className="ed-snap-sec">
        <span className="panel-title">Grid step</span>
        <Segmented label="Grid step" value={String(snapGrid)} onChange={(v) => setSnap(Number(v), undefined, true)}
          options={GRID_STEPS.map((g) => ({ id: String(g), label: cm(g) }))} />
      </div>
      <div className="ed-snap-sec">
        <span className="panel-title">Rotation steps</span>
        <Segmented label="Rotation steps" value={String(snapAngle)} onChange={(v) => setSnap(undefined, Number(v))}
          options={ANGLE_STEPS.map((a) => ({ id: String(a), label: `${a}°` }))} />
      </div>
      <p className="small muted ed-snap-note">Hold <kbd>Shift</kbd> while rotating for any angle. Arrow keys nudge by one grid step.</p>
    </Popover>
    </Tip>
  );
}

function IssuesChip({ evaluation, evaluating, onOpen }: { evaluation: Evaluation | null; evaluating: boolean; onOpen: () => void }) {
  const s = issueSummary(evaluation?.metrics.violations);
  const label = s ? s.label : "Checking the layout";
  return (
    <Tip content={<TipText title="Live checks" hint="Aisles, doors, exits, wheelchair routes and capacity are checked as you edit. Click for the list." />}>
      <button type="button" className={cx("ed-issues", s?.tone ?? "pending")} onClick={onOpen} aria-label={`Issues: ${label}`} aria-busy={evaluating || undefined}>
        {!s ? (
          <span className="ed-issue"><span className="spin" />Checking…</span>
        ) : s.parts.length ? (
          s.parts.map((p) => (
            <span key={p.tone} className={`ed-issue ${p.tone}`}>
              {p.tone === "err" ? <CircleAlert /> : <TriangleAlert />}{p.count}<span className="ed-issue-word">{p.word}</span>
            </span>
          ))
        ) : (
          <span className="ed-issue ok"><CircleCheck /><span className="ed-issue-word">No issues</span></span>
        )}
        {s && evaluating && <span className="ed-issue-busy" aria-hidden="true" />}
      </button>
    </Tip>
  );
}

function CapacityChip({ evaluation, onOpen }: { evaluation: Evaluation | null; onOpen: () => void }) {
  if (!evaluation) return null;
  const { capacity } = evaluation.metrics;
  const code = evaluation.metrics.code_capacity;
  const hint = `${capacity.seats} seats${capacity.standing ? ` + ${capacity.standing} standing` : ""}${code ? ` · code limit ≈ ${code}` : ""}`;
  return (
    <Tip content={<TipText title={`Capacity: ${capacity.total} people`} hint={`${hint}. Click for all metrics.`} />}>
      <button type="button" className="chip ed-cap" onClick={onOpen} aria-label={`Capacity: ${capacity.total} people`}>
        <Users /><span className="num">{capacity.total}</span>
      </button>
    </Tip>
  );
}

interface DecorResult { status: "sent" | "packaged" | "rejected" | "failed"; message?: string; http_status?: number; error?: string; package?: unknown }

function ExportMenu({ optionId, twinId, dirty, viewer, has3d }: {
  optionId: string; twinId: string; dirty: boolean; viewer: RefObject<ViewerHandle | null>; has3d: boolean;
}) {
  // DT-FR-72: hand the venue (layout + 3D asset links) to PRD 5 for styling.
  const sendToDecor = async () => {
    if (dirty) toast.info("Sending the last saved version (save to include your changes)");
    try {
      const r = await api.post<DecorResult>(`/twins/${twinId}/send-to-decor`, { option_id: optionId });
      if (r.status === "sent") return toast.success("Sent to the Decor Visualizer");
      if (r.package) {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([JSON.stringify(r.package, null, 2)], { type: "application/json" }));
        a.download = "venue-package.json";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
      }
      if (r.status === "packaged") toast.info(r.message ?? "Package downloaded; import it in the Decor Visualizer");
      else toast.error(`The Decor Visualizer ${r.status === "rejected" ? `rejected the venue (HTTP ${r.http_status})` : `could not be reached${r.error ? `: ${r.error}` : ""}`}`);
    } catch (e) { toast.error(e); }
  };
  const run = async (fmt: "glb" | "dxf" | "pdf" | "png") => {
    if (dirty && fmt !== "png") toast.info("Exporting the last saved version (save to include your changes)");
    try {
      if (fmt === "png") {
        const url = viewer.current?.screenshot();
        if (!url) return toast.error("Open the 3D view to export an image");
        const a = document.createElement("a");
        a.href = url;
        a.download = "view.png";
        a.click();
        return;
      }
      await download(`/options/${optionId}/export/${fmt}`, `option.${fmt}`);
    } catch (e) { toast.error(e); }
  };
  return (
    <Popover role="menu" label="Export" align="end" trigger={
      <button type="button" className="btn sm ed-export-btn" aria-label="Export"><Download /><span className="ed-btn-label">Export</span><ChevronDown className="ed-chev" /></button>
    }>
      {(close) => (
        <div className="menu ed-export-menu">
          <div className="menu-label">Download</div>
          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); run("glb"); }}><Box /><span className="grow">3D model</span><span className="menu-meta">.glb</span></button>
          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); run("dxf"); }}><PenTool /><span className="grow">CAD plan</span><span className="menu-meta">.dxf</span></button>
          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); run("pdf"); }}><FileText /><span className="grow">Dimensioned plan</span><span className="menu-meta">.pdf</span></button>
          <button type="button" role="menuitem" className="menu-item" disabled={!has3d} onClick={() => { close(); run("png"); }}>
            <Image /><span className="grow">{has3d ? "Image of the 3D view" : "Image (open the 3D view)"}</span><span className="menu-meta">.png</span>
          </button>
          <div className="menu-sep" />
          <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); sendToDecor(); }}><Send /><span className="grow">Send to Decor Visualizer</span></button>
        </div>
      )}
    </Popover>
  );
}

// ------------------------------------------------------------------------------------------- toolbar

export interface EditorToolbarProps {
  space: Space;
  editable: boolean;
  dirty: boolean;
  saving: boolean;
  evaluation: Evaluation | null;
  evaluating: boolean;
  available: LayerAvailability;
  viewer: RefObject<ViewerHandle | null>;
  canExport: boolean;
  onSave: () => void;
  /** Opens a side panel tab (issues, metrics). */
  onPanel: (tab: "issues" | "metrics") => void;
}

/**
 * The editor's single-row toolbar: title · tools · undo/redo · view and camera · layers and snapping · live
 * checks · export · save. Below 1000 px it scrolls sideways (with fading edges) instead of wrapping.
 */
export function EditorToolbar(p: EditorToolbarProps) {
  const option = useEditor((s) => s.option);
  const version = useEditor((s) => s.baseVersion);
  const split = useEditor((s) => s.split);
  if (!option) return null;
  return (
    <div className="toolbar ed-toolbar scroll-x" role="toolbar" aria-label="Editor">
      <TitleGroup space={p.space} option={option} version={version} dirty={p.dirty} />
      {p.editable && <><span className="toolsep" /><ToolPicker /></>}
      {p.editable && <><span className="toolsep" /><HistoryButtons /></>}
      <span className="toolsep" />
      <ViewPicker />
      <div className="ed-group">
        <LayersMenu available={p.available} />
        {p.editable && <SnapMenu />}
      </div>
      <span className="spacer" />
      <div className="ed-group">
        <IssuesChip evaluation={p.evaluation} evaluating={p.evaluating} onOpen={() => p.onPanel("issues")} />
        <CapacityChip evaluation={p.evaluation} onOpen={() => p.onPanel("metrics")} />
      </div>
      {(p.canExport || p.editable) && <span className="toolsep" />}
      <div className="ed-group">
        {p.canExport && <ExportMenu optionId={option.id} twinId={option.twin_id} dirty={p.dirty} viewer={p.viewer} has3d={split !== "2d"} />}
        {p.editable && (
          <Tip content={<TipText title="Save" hint={p.dirty ? "Save these changes as a new version" : "Everything is saved"} keys={["Ctrl", "S"]} />}>
            <button type="button" className="btn primary sm ed-save" disabled={!p.dirty || p.saving} onClick={p.onSave} aria-keyshortcuts="Control+S">
              {p.saving ? <span className="spin" /> : <Save />}Save
            </button>
          </Tip>
        )}
      </div>
    </div>
  );
}
