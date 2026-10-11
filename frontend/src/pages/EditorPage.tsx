import { Armchair, ChartColumn, ChevronDown, ChevronUp, Copy, History, Lock, MessagesSquare, Scissors, SlidersHorizontal, TriangleAlert, type LucideIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useBlocker, useNavigate, useParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { Layout, Option, Space, Twin, Vec2 } from "../api/types";
import { Confirm, ErrorBox, IconButton, Loading, Modal, Segmented, Tabs, useDocumentTitle } from "../components/ui";
import { ArrayDialog } from "../editor/ArrayDialog";
import { twinLayerAvailability, TOOLS, toolForKey, underlayImageUrl } from "../editor/editorModel";
import { InspectorPanel } from "../editor/InspectorPanel";
import { LibraryPanel } from "../editor/LibraryPanel";
import { NLBar, type NLPreview } from "../editor/NLBar";
import { CollabPanel, IssuesPanel, MetricsPanel, VersionsPanel } from "../editor/Panels";
import { EditorToolbar } from "../editor/Toolbar";
import { useMediaQuery } from "../editor/useMediaQuery";
import { polygonArea, uid } from "../lib/geometry";
import { useDebounced, useKey, useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { useAuth } from "../store/auth";
import { useEditor, type MeasureItem } from "../store/editor";
import { toast } from "../store/toast";
import { DIFF_COLORS } from "../theme/vizPalette";
import { Viewer3D, type ViewerHandle } from "../viewer/Viewer3D";
import "../editor/editor.css";

type PanelTab = "library" | "inspect" | "issues" | "metrics" | "versions" | "review";

const PANEL_TABS: { id: PanelTab; label: string; icon: LucideIcon }[] = [
  { id: "library", label: "Library", icon: Armchair },
  { id: "inspect", label: "Inspect", icon: SlidersHorizontal },
  { id: "issues", label: "Issues", icon: TriangleAlert },
  { id: "metrics", label: "Metrics", icon: ChartColumn },
  { id: "versions", label: "History", icon: History },
  { id: "review", label: "Review", icon: MessagesSquare },
];

/** Below this width the side panels fold into a tabbed sheet under the stage. */
const COMPACT_QUERY = "(max-width: 900px)";

const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

export default function EditorPage() {
  const { optionId } = useParams();
  const nav = useNavigate();
  const ed = useEditor();
  const can = useAuth((s) => s.can);
  const lib = useLibraryIndex();
  const compact = useMediaQuery(COMPACT_QUERY);
  const [twin, setTwin] = useState<Twin | null>(null);
  const [space, setSpace] = useState<Space | null>(null);
  const [underlayUrl, setUnderlayUrl] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState<PanelTab>("inspect");
  const [sheetOpen, setSheetOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<number | null>(null);
  const [preview, setPreview] = useState<NLPreview | null>(null);
  const [arrayFor, setArrayFor] = useState<string | null>(null);
  const viewer = useRef<ViewerHandle>(null);
  const editable = can("option:edit") && ed.option?.status !== "approved";
  useDocumentTitle(ed.option ? `${ed.option.name} · Editor` : undefined);

  const load = useCallback(async () => {
    setError(null);
    try {
      const opt = await api.get<Option & { layout: Layout }>(`/options/${optionId}`);
      ed.load(opt);
      const [t, s] = await Promise.all([api.get<Twin>(`/twins/${opt.twin_id}`), api.get<Space>(`/spaces/${opt.space_id}`)]);
      setTwin(t);
      setSpace(s);
      const ms = await api.get<MeasureItem[]>(`/twins/${opt.twin_id}/measurements`, { option_id: opt.id });
      ed.setMeasures(ms.map((m) => ({ ...m, saved: true })));
      // An imported floor plan stays visible under the drawing: find its signed image by storage key.
      if (opt.layout.underlay) {
        api.get<{ image_url: string | null; result: { image?: { key?: string } } | null }[]>(`/spaces/${opt.space_id}/floorplans`)
          .then((plans) => setUnderlayUrl(underlayImageUrl(opt.layout, plans)))
          .catch(() => setUnderlayUrl(null));
      } else {
        setUnderlayUrl(null);
      }
    } catch (e) {
      setError(e);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [optionId]);
  useEffect(() => { load(); }, [load]);

  // live server-side checks (debounced): aisles, doors, wheelchair routes, capacity, routes, sightlines
  const debounced = useDebounced(ed.layout, 450);
  useEffect(() => {
    if (!debounced) return;
    let alive = true;
    useEditor.setState({ evaluating: true });
    api.post("/layouts/evaluate", debounced).then((r) => alive && ed.setEvaluation(r, false))
      .catch((e) => {
        if (!alive) return;
        useEditor.setState({ evaluating: false });
        toast.error(e instanceof ApiError && e.status === 422 ? `The layout has a problem: ${e.message}` : e);
      });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced]);

  const dirty = ed.dirty();
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => { if (useEditor.getState().dirty()) { e.preventDefault(); e.returnValue = ""; } };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, []);

  const save = async (message?: string) => {
    const { layout, baseVersion, option } = useEditor.getState();
    if (!layout || !option) return;
    setSaving(true);
    try {
      const r = await api.put<Option & { layout: Layout }>(`/options/${option.id}/layout`, { layout, base_version: baseVersion, message: message || null });
      ed.markSaved(r);
      toast.success(`Saved as version ${r.version}`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && (e.detail as { code?: string } | undefined)?.code === "version_conflict") {
        setConflict((e.detail as { current_version: number }).current_version);
      } else toast.error(e);
    } finally {
      setSaving(false);
    }
  };

  const saveAsCopy = async () => {
    const { layout, option } = useEditor.getState();
    if (!layout || !option) return;
    try {
      const copy = await api.post<Option>(`/options/${option.id}/duplicate`, { name: `${option.name} (my changes)` });
      const r = await api.put<Option>(`/options/${copy.id}/layout`, { layout, base_version: copy.version, message: "changes saved after a conflict" });
      useEditor.setState({ savedJson: JSON.stringify(layout) });
      nav(`/options/${r.id}`);
    } catch (e) { toast.error(e); }
  };

  const duplicate = async () => {
    const option = useEditor.getState().option;
    if (!option) return;
    try {
      const copy = await api.post<Option>(`/options/${option.id}/duplicate`, { name: `${option.name} (copy)` });
      toast.success(`Created “${copy.name}” — it is yours to change`);
      nav(`/options/${copy.id}`);
    } catch (e) { toast.error(e); }
  };

  // keyboard shortcuts
  useKey((e) => {
    const s = useEditor.getState();
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); if (e.shiftKey) s.redo(); else s.undo(); return; }
    if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); s.redo(); return; }
    if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); if (editable) save(); return; }
    if (!editable) return;
    if (mod && e.key.toLowerCase() === "a") { e.preventDefault(); s.select(s.layout?.objects.map((o) => o.id) || []); return; }
    if (mod && e.key.toLowerCase() === "d") {
      e.preventDefault();
      const ids = new Set(s.selection);
      const copies = (s.layout?.objects || []).filter((o) => ids.has(o.id)).map((o) => ({ ...structuredClone(o), id: uid("obj"), position: [o.position[0] + 0.5, o.position[1] - 0.5] as Vec2, locked: false }));
      if (copies.length) { s.apply((d) => { d.objects.push(...copies); }); s.select(copies.map((c) => c.id)); }
      return;
    }
    if (e.key === "Escape") { s.setTool("select"); s.select([]); return; }
    if (e.key === "Delete" || e.key === "Backspace") {
      if (!s.selection.length) return;
      const ids = new Set(s.selection);
      s.apply((d) => {
        d.objects = d.objects.filter((o) => !ids.has(o.id) || o.locked);
        d.walls = d.walls.filter((w) => !ids.has(w.id));
        const walls = new Set(d.walls.map((w) => w.id));
        d.openings = d.openings.filter((o) => !ids.has(o.id) && walls.has(o.wall_id));
        d.zones = d.zones.filter((z) => !ids.has(z.id));
        d.key_points = d.key_points.filter((k) => !ids.has(k.id));
        d.columns = d.columns.filter((c) => !ids.has(c.id));
      });
      s.select([]);
      return;
    }
    if ((e.key === "r" || e.key === "R") && s.tool === "select" && s.selection.length) {
      const ids = new Set(s.selection);
      const da = e.shiftKey ? Math.PI / 12 : Math.PI / 2;
      s.apply((d) => { for (const o of d.objects) if (ids.has(o.id) && !o.locked) o.rotation = ((o.rotation + da + Math.PI) % (2 * Math.PI)) - Math.PI; });
      return;
    }
    if (e.key.startsWith("Arrow") && s.selection.length) {
      e.preventDefault();
      const step = e.shiftKey ? 1 : s.snapOn ? s.snapGrid : 0.01;
      const [dx, dy] = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[e.key] as [number, number];
      const ids = new Set(s.selection);
      s.apply((d) => { for (const o of d.objects) if (ids.has(o.id) && !o.locked) o.position = [o.position[0] + dx, o.position[1] + dy]; });
      return;
    }
    const t = mod || e.altKey ? null : toolForKey(e.key);
    if (t) {
      s.setTool(t);
      if (t !== "select" && s.split === "3d") s.setSplit("split");
    }
  }, [editable]);

  const onMeasure = async (kind: "distance" | "area", pts: Vec2[]) => {
    const points = pts.map(([x, y]) => [x, y, 0] as [number, number, number]);
    const local: MeasureItem = { id: uid("m"), kind, points, value: kind === "area" ? polygonArea(pts) : pts.slice(1).reduce((s, p, i) => s + Math.hypot(p[0] - pts[i][0], p[1] - pts[i][1]), 0) };
    ed.setMeasures([...useEditor.getState().measures, local]);
    if (!twin) return;
    try {
      const m = await api.post<MeasureItem>(`/twins/${twin.id}/measurements`, { kind, points, option_id: ed.option?.id });
      ed.setMeasures(useEditor.getState().measures.map((x) => (x.id === local.id ? { ...m, saved: true } : x)));
    } catch (e) { toast.error(e); }
  };

  // NL preview: removed objects as red ghosts, added ones green, moved ones amber
  const ghost = useMemo(() => {
    if (!preview) return null;
    const colors = new Map<string, string>();
    const after = new Set(preview.layout.objects.map((o) => o.id));
    preview.removedLayout.objects.forEach((o) => { if (!after.has(o.id)) colors.set(o.id, DIFF_COLORS.removed); });
    return { layout: { ...preview.removedLayout, objects: preview.removedLayout.objects.filter((o) => !after.has(o.id)) }, colors };
  }, [preview]);
  const diffColors = useMemo(() => {
    if (!preview) return undefined;
    const m = new Map<string, string>();
    preview.added.forEach((id) => m.set(id, DIFF_COLORS.added));
    preview.moved.forEach((id) => m.set(id, DIFF_COLORS.moved));
    return m;
  }, [preview]);

  const openPanel = useCallback((t: PanelTab) => {
    setTab(t);
    setSheetOpen(true);
  }, []);

  if (error) {
    return (
      <div className="page">
        <ErrorBox error={error instanceof ApiError && error.status === 404 ? "This option no longer exists, or you don't have access to it." : error} retry={load} />
      </div>
    );
  }
  if (!ed.layout || !ed.option || !space || ed.option.id !== optionId) return <Loading what="Opening the editor" />;
  const shown = preview ? preview.layout : ed.layout;
  const ev = ed.evaluation;
  const violatingIds = new Set((ev?.violations || []).filter((v) => v.severity === "error").flatMap((v) => v.element_ids));
  const arrayTemplate = arrayFor ? ed.layout.objects.find((o) => o.id === arrayFor) : undefined;
  const assets = twin ? { ...twin.assets, urls: twin.asset_urls } : undefined;
  const available = twinLayerAvailability(twin?.asset_urls, ed.layout);
  const activeTool = TOOLS.find((t) => t.id === ed.tool);
  const issueCount = ev ? ev.metrics.violations.errors + ev.metrics.violations.warnings : 0;

  const tabDefs = (ids: PanelTab[]) => PANEL_TABS.filter((t) => ids.includes(t.id)).map(({ id, label, icon: Icon }) => ({
    id,
    icon: <Icon />,
    label: (
      <>
        <span className="ed-tab-label">{label}</span>
        {id === "issues" && issueCount > 0 && <span className={cx("badge", ev?.metrics.violations.errors ? "err" : "warn")}>{issueCount}</span>}
      </>
    ),
  }));

  const panel = (t: PanelTab) => {
    switch (t) {
      case "library":
        return editable
          ? <LibraryPanel spaceType={space.type} />
          : <ViewOnlyNote approved={ed.option?.status === "approved"} canEdit={can("option:edit")} onDuplicate={duplicate} />;
      case "inspect":
        return <fieldset className="ed-fieldset" disabled={!editable}><InspectorPanel onArray={() => setArrayFor(ed.selection[0] || null)} /></fieldset>;
      case "issues":
        return <IssuesPanel evaluation={ev} />;
      case "metrics":
        return <MetricsPanel evaluation={ev} routesOn={ed.layers.routes} onToggleRoutes={() => ed.toggleLayer("routes")} />;
      case "versions":
        return <VersionsPanel option={ed.option!} dirty={dirty} canRestore={editable} onRestored={(o) => ed.load(o)} />;
      case "review":
        return <CollabPanel option={ed.option!} onStatus={(st) => useEditor.setState((s) => ({ option: s.option ? { ...s.option, status: st } : s.option }))} />;
    }
  };
  const rightTab: PanelTab = tab === "library" ? "inspect" : tab;

  return (
    <div className={cx("editor", compact ? "ed-compact" : "ed-wide")}>
      <EditorToolbar space={space} editable={editable} dirty={dirty} saving={saving} evaluation={ev} evaluating={ed.evaluating}
        available={available} viewer={viewer} canExport={can("export")} onSave={() => save()} onPanel={openPanel} />
      {!compact && <aside className="side ed-side ed-lib" aria-label="Library">{panel("library")}</aside>}
      <div className={cx("stage", ed.split === "split" && "split")} data-split={ed.split}>
        {ed.split !== "3d" && (
          <div className="ed-pane">
            <PlanCanvas layout={shown} library={lib.data} editable={editable && !preview} violations={ed.layers.violations ? ev?.violations : []}
              routes={ed.layers.routes ? ev?.metrics.routes : undefined} measures={ed.layers.measurements ? ed.measures : []} ghost={ghost} diffColors={diffColors}
              highlight={ed.highlight} underlayUrl={ed.layers.underlay ? underlayUrl : null} onMeasure={onMeasure} />
            {editable && !preview && (ed.tool === "place" || activeTool?.howTo) && (
              <div className="ed-hint" role="status">
                {ed.tool === "place" && ed.placing
                  ? <><b>{ed.placing.name}</b><span>Click to place · <kbd>R</kbd> rotates · <kbd>Esc</kbd> stops</span></>
                  : <><b>{activeTool!.label}</b><span>{activeTool!.howTo} · <kbd>Esc</kbd> cancels</span></>}
              </div>
            )}
          </div>
        )}
        {ed.split !== "2d" && (
          <div className="ed-pane">
            <Viewer3D ref={viewer} layout={shown} library={lib.data} mode={ed.view} layers={ed.layers} selection={ed.selection} violating={violatingIds}
              highlight={ed.highlight} cutHeight={ed.cutHeight} assets={assets} routes={ev?.metrics.routes} violations={ev?.violations} measures={ed.measures}
              ghost={ghost} diffColors={diffColors} focus={ed.focus} onError={toast.error}
              onObjectClick={(o, add) => ed.select([o.id], add)} onEmptyClick={() => ed.tool === "select" && ed.select([])} />
            <CutControl />
            {ed.view === "walk" && <div className="ed-hint ed-hint-top" role="status"><b>Walk through</b><span>Click the view to look around · <kbd>W</kbd><kbd>A</kbd><kbd>S</kbd><kbd>D</kbd> to walk · <kbd>Esc</kbd> stops</span></div>}
          </div>
        )}
        {editable && <div className="ed-nl-dock"><NLBar optionId={ed.option.id} onPreview={setPreview} /></div>}
        {compact && (
          <div className="ed-viewhud">
            <Segmented label="View" value={ed.split} onChange={ed.setSplit}
              options={[{ id: "2d", label: "2D" }, { id: "split", label: "Both" }, { id: "3d", label: "3D" }]} />
          </div>
        )}
      </div>
      {!compact ? (
        <aside className="side right ed-side ed-details" aria-label="Details">
          <div className="ed-side-head">
            <Tabs<PanelTab> size="sm" value={rightTab} onChange={setTab} tabs={tabDefs(["inspect", "issues", "metrics", "versions", "review"])} />
          </div>
          <div className="ed-side-body" role="tabpanel">{panel(rightTab)}</div>
        </aside>
      ) : (
        <section className={cx("ed-sheet", sheetOpen && "open")} aria-label="Editor panels">
          <div className="ed-sheet-bar">
            <Tabs<PanelTab> size="sm" value={tab} tabs={tabDefs(PANEL_TABS.map((t) => t.id))}
              onChange={(t) => {
                if (t === tab && sheetOpen) setSheetOpen(false);
                else openPanel(t);
              }} />
            <IconButton icon={sheetOpen ? <ChevronDown /> : <ChevronUp />} label={sheetOpen ? "Hide the panel" : "Show the panel"} variant="ghost" size="sm"
              aria-expanded={sheetOpen} onClick={() => setSheetOpen((o) => !o)} />
          </div>
          {sheetOpen && <div className="ed-sheet-body" role="tabpanel">{panel(tab)}</div>}
        </section>
      )}
      {arrayTemplate && <ArrayDialog template={arrayTemplate} onClose={() => setArrayFor(null)} />}
      {conflict !== null && (
        <Modal title="Someone else saved this option" onClose={() => setConflict(null)} footer={<>
          <button type="button" className="btn" onClick={() => { setConflict(null); load(); }}>Discard mine and reload</button>
          <button type="button" className="btn primary" onClick={() => { setConflict(null); saveAsCopy(); }}>Save mine as a new option</button>
        </>}>
          <p>The option is now at version {conflict}. Your changes were not saved, so nothing was overwritten.</p>
        </Modal>
      )}
      {blocker.state === "blocked" && (
        <Confirm title="Leave without saving?" text="Your changes to this option have not been saved yet." danger confirmLabel="Leave"
          onClose={() => blocker.reset?.()} onConfirm={() => blocker.proceed?.()} />
      )}
    </div>
  );
}

function ViewOnlyNote({ approved, canEdit, onDuplicate }: { approved: boolean; canEdit: boolean; onDuplicate: () => void }) {
  return (
    <div className="ed-viewonly">
      <span className="ed-viewonly-icon" aria-hidden="true"><Lock /></span>
      <b>{approved ? "This option is approved" : "View only"}</b>
      <p className="small muted">
        {approved
          ? "Approved options are locked, so everyone sees exactly what was signed off. Make a copy to try changes."
          : "Your role can look around and read the checks, but not change the layout."}
      </p>
      {approved && canEdit && <button type="button" className="btn sm" onClick={onDuplicate}><Copy />Duplicate to edit</button>}
    </div>
  );
}

function CutControl() {
  const cutHeight = useEditor((s) => s.cutHeight);
  const setCut = useEditor((s) => s.setCut);
  const on = cutHeight !== null;
  return (
    <div className={cx("ed-cut", on && "on")}>
      <label className="ed-cut-toggle">
        <input type="checkbox" role="switch" className="ed-toggle" checked={on} onChange={(e) => setCut(e.target.checked ? 1.6 : null)} />
        <Scissors />Cut view
      </label>
      {on && (
        <>
          <input type="range" min={0.3} max={4} step={0.05} value={cutHeight} onChange={(e) => setCut(Number(e.target.value))} aria-label="Slice height" />
          <span className="mono">{cutHeight.toFixed(2)} m</span>
        </>
      )}
    </div>
  );
}
