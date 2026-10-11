import { create } from "zustand";

import type { Evaluation, Layout, LibraryItem, Option, Vec2 } from "../api/types";
import { cloneLayout } from "../lib/geometry";

export type Tool = "select" | "place" | "wall" | "door" | "window" | "zone" | "keypoint" | "measure" | "area";
export type ViewMode = "orbit" | "plan" | "walk";
export type Split = "2d" | "3d" | "split";

export interface Layers {
  photoreal: boolean; clean: boolean; points: boolean; plan: boolean; zones: boolean; measurements: boolean;
  heatmap: boolean; violations: boolean; routes: boolean; underlay: boolean; ceiling: boolean;
}

export interface MeasureItem { id: string; kind: "distance" | "area" | "clearance" | "height"; points: [number, number, number][]; value: number; label?: string | null; saved?: boolean }

const MAX_UNDO = 200;

interface EditorState {
  option: Option | null;
  baseVersion: number;
  layout: Layout | null;
  savedJson: string;
  undoStack: Layout[];
  redoStack: Layout[];
  gestureStart: Layout | null;
  selection: string[];
  tool: Tool;
  placing: LibraryItem | null;
  view: ViewMode;
  split: Split;
  layers: Layers;
  cutHeight: number | null;
  snapGrid: number;
  snapAngleDeg: number;
  snapOn: boolean;
  evaluation: Evaluation | null;
  evaluating: boolean;
  measures: MeasureItem[];
  focus: Vec2 | null;
  highlight: string[];

  load: (opt: Option & { layout: Layout }) => void;
  apply: (fn: (draft: Layout) => void, opts?: { transient?: boolean }) => void;
  beginGesture: () => void;
  endGesture: () => void;
  replaceLayout: (layout: Layout, pushUndo?: boolean) => void;
  undo: () => void;
  redo: () => void;
  select: (ids: string[], additive?: boolean) => void;
  setTool: (t: Tool, placing?: LibraryItem | null) => void;
  setView: (v: ViewMode) => void;
  setSplit: (s: Split) => void;
  toggleLayer: (k: keyof Layers, value?: boolean) => void;
  setCut: (h: number | null) => void;
  setSnap: (grid?: number, angle?: number, on?: boolean) => void;
  setEvaluation: (e: Evaluation | null, busy?: boolean) => void;
  markSaved: (opt: Option & { layout: Layout }) => void;
  setMeasures: (m: MeasureItem[]) => void;
  setFocus: (p: Vec2 | null) => void;
  setHighlight: (ids: string[]) => void;
  dirty: () => boolean;
}

export const useEditor = create<EditorState>((set, get) => ({
  option: null,
  baseVersion: 0,
  layout: null,
  savedJson: "",
  undoStack: [],
  redoStack: [],
  gestureStart: null,
  selection: [],
  tool: "select",
  placing: null,
  view: "orbit",
  split: "split",
  layers: { photoreal: false, clean: true, points: false, plan: true, zones: true, measurements: true, heatmap: false,
    violations: true, routes: false, underlay: true, ceiling: false },
  cutHeight: null,
  snapGrid: 0.05,
  snapAngleDeg: 15,
  snapOn: true,
  evaluation: null,
  evaluating: false,
  measures: [],
  focus: null,
  highlight: [],

  load: (opt) => set({
    option: opt, baseVersion: opt.version, layout: cloneLayout(opt.layout), savedJson: JSON.stringify(opt.layout),
    undoStack: [], redoStack: [], selection: [], tool: "select", placing: null, evaluation: null, highlight: [],
  }),
  apply: (fn, opts) => {
    const cur = get().layout;
    if (!cur) return;
    const next = cloneLayout(cur);
    fn(next);
    if (opts?.transient || get().gestureStart) {
      set({ layout: next });
      return;
    }
    set((s) => ({ layout: next, undoStack: [...s.undoStack.slice(-MAX_UNDO + 1), cur], redoStack: [] }));
  },
  beginGesture: () => {
    const cur = get().layout;
    if (cur && !get().gestureStart) set({ gestureStart: cur });
  },
  endGesture: () => {
    const start = get().gestureStart;
    if (!start) return;
    const changed = JSON.stringify(start) !== JSON.stringify(get().layout);
    set((s) => ({ gestureStart: null, ...(changed ? { undoStack: [...s.undoStack.slice(-MAX_UNDO + 1), start], redoStack: [] } : {}) }));
  },
  replaceLayout: (layout, pushUndo = true) => {
    const cur = get().layout;
    set((s) => ({ layout: cloneLayout(layout), ...(pushUndo && cur ? { undoStack: [...s.undoStack.slice(-MAX_UNDO + 1), cur], redoStack: [] } : {}) }));
  },
  undo: () => {
    const { undoStack, layout } = get();
    if (!undoStack.length || !layout) return;
    const prev = undoStack[undoStack.length - 1];
    const ids = new Set(prev.objects.map((o) => o.id));
    set((s) => ({ layout: prev, undoStack: s.undoStack.slice(0, -1), redoStack: [...s.redoStack, layout], selection: s.selection.filter((i) => ids.has(i)) }));
  },
  redo: () => {
    const { redoStack, layout } = get();
    if (!redoStack.length || !layout) return;
    const next = redoStack[redoStack.length - 1];
    set((s) => ({ layout: next, redoStack: s.redoStack.slice(0, -1), undoStack: [...s.undoStack, layout] }));
  },
  select: (ids, additive) => set((s) => {
    if (!additive) return { selection: ids };
    // shift-click toggles: remove when everything clicked is already selected, otherwise add
    const cur = new Set(s.selection);
    const allIn = ids.every((i) => cur.has(i));
    ids.forEach((i) => (allIn ? cur.delete(i) : cur.add(i)));
    return { selection: [...cur] };
  }),
  setTool: (tool, placing = null) => set({ tool, placing, selection: tool === "select" ? get().selection : [] }),
  setView: (view) => set({ view }),
  setSplit: (split) => set({ split }),
  toggleLayer: (k, value) => set((s) => ({ layers: { ...s.layers, [k]: value ?? !s.layers[k] } })),
  setCut: (cutHeight) => set({ cutHeight }),
  setSnap: (grid, angle, on) => set((s) => ({ snapGrid: grid ?? s.snapGrid, snapAngleDeg: angle ?? s.snapAngleDeg, snapOn: on ?? s.snapOn })),
  setEvaluation: (evaluation, busy = false) => set({ evaluation, evaluating: busy }),
  markSaved: (opt) => set({ option: opt, baseVersion: opt.version, savedJson: JSON.stringify(opt.layout) }),
  setMeasures: (measures) => set({ measures }),
  setFocus: (focus) => set({ focus }),
  setHighlight: (highlight) => set({ highlight }),
  dirty: () => {
    const { layout, savedJson } = get();
    return !!layout && JSON.stringify(layout) !== savedJson;
  },
}));
