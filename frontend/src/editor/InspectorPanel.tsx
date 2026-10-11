import {
  AlignCenterHorizontal,
  AlignCenterVertical,
  AlignEndHorizontal,
  AlignEndVertical,
  AlignHorizontalDistributeCenter,
  AlignStartHorizontal,
  AlignStartVertical,
  AlignVerticalDistributeCenter,
  Grid3x3,
  Layers as LayersIcon,
  Lock,
  MousePointer2,
  Plus,
  ScanSearch,
  Trash2,
} from "lucide-react";
import type { ReactNode } from "react";

import type { ConstraintConfig, KeyPointKind, Layout, LayoutObject, Opening, Wall, Zone, ZoneKind } from "../api/types";
import { KEYPOINT_KINDS, ZONE_KINDS } from "../api/types";
import { Field, NumberInput, Segmented } from "../components/ui";
import { bbox, dist, footprint, uid } from "../lib/geometry";
import { useLibraryIndex } from "../lib/hooks";
import { useEditor } from "../store/editor";
import { sentence } from "./editorModel";
import { Tip, TipText } from "./Tooltip";

const DEG = 180 / Math.PI;

function Sec({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="ed-sec">
      <div className="ed-sec-head"><span className="panel-title">{title}</span>{aside}</div>
      {children}
    </section>
  );
}

function Head({ swatch, title, sub, icon }: { swatch?: string | null; title: ReactNode; sub?: ReactNode; icon?: ReactNode }) {
  return (
    <header className="ed-insp-head">
      {swatch ? <span className="swatch lg" style={{ background: swatch }} aria-hidden="true" /> : icon && <span className="ed-insp-icon" aria-hidden="true">{icon}</span>}
      <div className="grow">
        <h3>{title}</h3>
        {sub && <div className="small muted">{sub}</div>}
      </div>
    </header>
  );
}

export function InspectorPanel({ onArray }: { onArray: () => void }) {
  const { layout, selection, apply, select } = useEditor();
  const lib = useLibraryIndex();
  if (!layout) return null;
  const objs = layout.objects.filter((o) => selection.includes(o.id));
  if (selection.length === 0) return <LayoutSettings layout={layout} />;
  if (objs.length > 1 || (objs.length >= 1 && selection.length > 1)) return <MultiObjects objs={objs} onArray={onArray} />;
  const id = selection[0];
  const o = layout.objects.find((x) => x.id === id);
  const upd = <T,>(fn: (x: T) => void, coll: keyof Layout) => apply((d) => {
    const el = (d[coll] as unknown as T[]).find((x) => (x as { id: string }).id === id);
    if (el) fn(el);
  });
  const remove = () => {
    apply((d) => {
      d.objects = d.objects.filter((x) => x.id !== id);
      d.walls = d.walls.filter((x) => x.id !== id);
      d.openings = d.openings.filter((x) => x.id !== id && x.wall_id !== id);
      d.zones = d.zones.filter((x) => x.id !== id);
      d.key_points = d.key_points.filter((x) => x.id !== id);
      d.columns = d.columns.filter((x) => x.id !== id);
      d.rooms = d.rooms.filter((x) => x.id !== id);
    });
    select([]);
  };
  const del = (what = "") => <button type="button" className="btn sm danger" onClick={remove}><Trash2 />{what ? `Delete ${what}` : "Delete"}</button>;

  if (o) {
    const item = o.library_id ? lib.data?.get(o.library_id) : undefined;
    const updO = (fn: (x: LayoutObject) => void) => upd<LayoutObject>(fn, "objects");
    const color = o.material?.color || item?.color || "#B9A79D";
    const source = o.source === "detected" ? "Found in the scan" : o.source === "generated" ? "Auto-generated" : o.source === "imported" ? "Imported" : null;
    return (
      <div className="ed-insp">
        <Head swatch={color} title={o.label || item?.name || sentence(o.category)}
          sub={<>{sentence(o.category)}{source && <> · {source}</>}{o.locked && <> · <Lock className="ed-inline-icon" />locked</>}</>} />
        <Field label="Label"><input value={o.label || ""} placeholder={item?.name || sentence(o.category)} onChange={(e) => updO((x) => { x.label = e.target.value || null; })} /></Field>
        <Sec title="Position">
          <div className="ed-grid3">
            <Field label="X (m)"><NumberInput value={o.position[0]} onCommit={(v) => updO((x) => { x.position = [v, x.position[1]]; })} /></Field>
            <Field label="Y (m)"><NumberInput value={o.position[1]} onCommit={(v) => updO((x) => { x.position = [x.position[0], v]; })} /></Field>
            <Field label="Turn (°)"><NumberInput value={o.rotation * DEG} step={1} onCommit={(v) => updO((x) => { x.rotation = ((((v / DEG) + Math.PI) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI) - Math.PI; })} /></Field>
          </div>
        </Sec>
        <Sec title="Size" aside={item && !item.resizable ? <span className="xsmall muted">fixed footprint</span> : undefined}>
          <div className="ed-grid3">
            <Field label="Width"><NumberInput value={o.size[0]} min={0.05} max={100} disabled={item && !item.resizable} onCommit={(v) => updO((x) => { x.size = [v, x.size[1], x.size[2]]; })} /></Field>
            <Field label="Depth"><NumberInput value={o.size[1]} min={0.05} max={100} disabled={item && !item.resizable} onCommit={(v) => updO((x) => { x.size = [x.size[0], v, x.size[2]]; })} /></Field>
            <Field label="Height"><NumberInput value={o.size[2]} min={0.01} max={50} onCommit={(v) => updO((x) => { x.size = [x.size[0], x.size[1], v]; })} /></Field>
          </div>
        </Sec>
        <Sec title="Details">
          <div className="ed-grid3">
            <Field label="Elevation"><NumberInput value={o.elevation} min={0} max={20} onCommit={(v) => updO((x) => { x.elevation = v; })} /></Field>
            <Field label="Seats"><NumberInput value={o.seats} step={1} min={0} max={1000} onCommit={(v) => updO((x) => { x.seats = Math.round(v); })} /></Field>
            <Field label="Colour"><input type="color" value={color} onChange={(e) => updO((x) => { x.material = { ...(x.material || {}), color: e.target.value }; })} /></Field>
          </div>
          <label className="row small ed-check"><input type="checkbox" checked={!!o.locked} onChange={(e) => updO((x) => { x.locked = e.target.checked; })} />Lock in place (cannot be moved)</label>
        </Sec>
        {(o.source === "detected" || o.scan_block) && (
          <div className="info-box small row ed-note">
            <ScanSearch className="box-icon" />
            <span>
              {o.source === "detected" && <>Detected in the scan{o.confidence !== null && o.confidence !== undefined ? ` with ${(o.confidence * 100).toFixed(0)}% confidence` : ""}. </>}
              {o.scan_block && <>Scanned shape{o.scan_block.suggested_label ? `, looks like: ${o.scan_block.suggested_label}` : ""}.</>}
            </span>
          </div>
        )}
        <div className="ed-actions">
          <button type="button" className="btn sm" onClick={onArray}><Grid3x3 />Repeat in a grid or arc…</button>
          {del()}
        </div>
      </div>
    );
  }
  const w = layout.walls.find((x) => x.id === id);
  if (w) return <WallInspector w={w} upd={(fn) => upd<Wall>(fn, "walls")} remove={del("wall")} />;
  const op = layout.openings.find((x) => x.id === id);
  if (op) {
    const wall = layout.walls.find((x) => x.id === op.wall_id);
    const L = wall ? dist(wall.a, wall.b) : 10;
    const updOp = (fn: (x: Opening) => void) => upd<Opening>(fn, "openings");
    return (
      <div className="ed-insp">
        <Head title={sentence(op.kind === "opening" ? "Open passage" : op.kind)} sub={`On a ${fmtLen(L)} wall`} />
        <Segmented label="Kind" value={op.kind} onChange={(k) => updOp((x) => {
          x.kind = k;
          if (k === "window") { x.sill = 0.9; x.height = 1.4; } else { x.sill = 0; x.height = 2.1; }
        })} options={[{ id: "door", label: "Door" }, { id: "window", label: "Window" }, { id: "opening", label: "Passage" }]} />
        <Sec title="Size and place">
          <div className="ed-grid2">
            <Field label="Width"><NumberInput value={op.width} min={0.3} max={L} onCommit={(v) => updOp((x) => { x.width = v; })} /></Field>
            <Field label="Height"><NumberInput value={op.height} min={0.3} max={10} onCommit={(v) => updOp((x) => { x.height = v; })} /></Field>
            <Field label="From wall start"><NumberInput value={op.offset} min={0} max={L} onCommit={(v) => updOp((x) => { x.offset = v; })} /></Field>
            {op.kind === "window" && <Field label="Sill height"><NumberInput value={op.sill} min={0} max={5} onCommit={(v) => updOp((x) => { x.sill = v; })} /></Field>}
          </div>
        </Sec>
        {op.kind !== "window" && (
          <Sec title="Door">
            <Field label="Swing"><select value={op.swing} onChange={(e) => updOp((x) => { x.swing = e.target.value as Opening["swing"]; })}>
              {(["in", "out", "double", "sliding", "none"] as const).map((s) => <option key={s} value={s}>{s === "none" ? "No door leaf" : sentence(s)}</option>)}</select></Field>
            <label className="row small ed-check"><input type="checkbox" checked={op.is_entrance} onChange={(e) => updOp((x) => { x.is_entrance = e.target.checked; })} />Main entrance</label>
            <label className="row small ed-check"><input type="checkbox" checked={op.is_exit} onChange={(e) => updOp((x) => { x.is_exit = e.target.checked; })} />Fire exit (keeps its clearance free)</label>
          </Sec>
        )}
        <div className="ed-actions">{del(op.kind === "window" ? "window" : op.kind === "door" ? "door" : "passage")}</div>
      </div>
    );
  }
  const z = layout.zones.find((x) => x.id === id);
  if (z) {
    const updZ = (fn: (x: Zone) => void) => upd<Zone>(fn, "zones");
    return (
      <div className="ed-insp">
        <Head swatch={z.color || null} title={z.name || "Zone"} sub={`${sentence(z.kind)} zone`} />
        <Field label="Name"><input value={z.name} onChange={(e) => updZ((x) => { x.name = e.target.value; })} /></Field>
        <div className="ed-grid2">
          <Field label="Kind"><select value={z.kind} onChange={(e) => updZ((x) => { x.kind = e.target.value as ZoneKind; })}>
            {ZONE_KINDS.map((k) => <option key={k} value={k}>{sentence(k)}</option>)}</select></Field>
          <Field label="Colour"><input type="color" value={z.color || "#7CB342"} onChange={(e) => updZ((x) => { x.color = e.target.value; })} /></Field>
        </div>
        {(z.kind === "standing" || z.standing_density) && (
          <Field label="Standing density" hint="People per square metre"><NumberInput value={z.standing_density || 2} min={0.1} max={6} onCommit={(v) => updZ((x) => { x.standing_density = v; })} /></Field>
        )}
        {z.prd1_zone_id && <span className="small muted">Synced with PRD 1 zone {z.prd1_zone_id}</span>}
        <div className="ed-actions">{del("zone")}</div>
      </div>
    );
  }
  const k = layout.key_points.find((x) => x.id === id);
  if (k) {
    return (
      <div className="ed-insp">
        <Head title={k.name || "Key point"} sub={`${sentence(k.kind)} · key point`} />
        <Field label="Name"><input value={k.name} onChange={(e) => upd<{ name: string }>((x) => { x.name = e.target.value; }, "key_points")} /></Field>
        <Field label="Kind" hint="Key points anchor walking distances, e.g. kitchen → tables or entrance → stage.">
          <select value={k.kind} onChange={(e) => upd<{ kind: KeyPointKind }>((x) => { x.kind = e.target.value as KeyPointKind; }, "key_points")}>
            {KEYPOINT_KINDS.map((kk) => <option key={kk} value={kk}>{sentence(kk)}</option>)}</select>
        </Field>
        <div className="ed-actions">{del("point")}</div>
      </div>
    );
  }
  return <div className="ed-insp"><Head title="Selected element" /><div className="ed-actions">{del()}</div></div>;
}

const fmtLen = (m: number) => `${m.toFixed(2)} m`;

function WallInspector({ w, upd, remove }: { w: Wall; upd: (fn: (x: Wall) => void) => void; remove: ReactNode }) {
  const L = dist(w.a, w.b);
  return (
    <div className="ed-insp">
      <Head title={w.kind === "wall" ? "Wall" : sentence(w.kind)} sub={`${fmtLen(L)} long${w.source === "detected" && w.confidence ? ` · detected with ${(w.confidence * 100).toFixed(0)}% confidence` : ""}`} />
      <Sec title="Size">
        <div className="ed-grid3">
          <Field label="Length"><NumberInput value={L} min={0.05} max={500} onCommit={(v) => upd((x) => {
            const ux = (x.b[0] - x.a[0]) / L, uy = (x.b[1] - x.a[1]) / L;
            x.b = [x.a[0] + ux * v, x.a[1] + uy * v];
          })} /></Field>
          <Field label="Thickness"><NumberInput value={w.thickness} min={0.02} max={2} onCommit={(v) => upd((x) => { x.thickness = v; })} /></Field>
          <Field label="Height"><NumberInput value={w.height} min={0.3} max={30} onCommit={(v) => upd((x) => { x.height = v; })} /></Field>
        </div>
      </Sec>
      <Field label="Kind"><select value={w.kind} onChange={(e) => upd((x) => { x.kind = e.target.value as Wall["kind"]; })}>
        <option value="wall">Wall</option><option value="partition">Partition</option><option value="glass">Glass</option><option value="railing">Railing</option></select></Field>
      <div className="ed-actions">{remove}</div>
    </div>
  );
}

const ALIGN = [
  { mode: "left", label: "Align left edges", icon: AlignStartVertical },
  { mode: "cx", label: "Align centres side to side", icon: AlignCenterVertical },
  { mode: "right", label: "Align right edges", icon: AlignEndVertical },
  { mode: "top", label: "Align top edges", icon: AlignStartHorizontal },
  { mode: "cy", label: "Align centres top to bottom", icon: AlignCenterHorizontal },
  { mode: "bottom", label: "Align bottom edges", icon: AlignEndHorizontal },
] as const;

function MultiObjects({ objs, onArray }: { objs: LayoutObject[]; onArray: () => void }) {
  const { apply, select, selection } = useEditor();
  const ids = new Set(objs.map((o) => o.id));
  const boxes = objs.map((o) => bbox(footprint(o)));
  const align = (mode: (typeof ALIGN)[number]["mode"]) => apply((d) => {
    const x0 = Math.min(...boxes.map((b) => b[0])), x1 = Math.max(...boxes.map((b) => b[2]));
    const y0 = Math.min(...boxes.map((b) => b[1])), y1 = Math.max(...boxes.map((b) => b[3]));
    for (const o of d.objects) {
      if (!ids.has(o.id) || o.locked) continue;
      const b = bbox(footprint(o));
      if (mode === "left") o.position = [o.position[0] + x0 - b[0], o.position[1]];
      if (mode === "right") o.position = [o.position[0] + x1 - b[2], o.position[1]];
      if (mode === "bottom") o.position = [o.position[0], o.position[1] + y0 - b[1]];
      if (mode === "top") o.position = [o.position[0], o.position[1] + y1 - b[3]];
      if (mode === "cx") o.position = [(x0 + x1) / 2, o.position[1]];
      if (mode === "cy") o.position = [o.position[0], (y0 + y1) / 2];
    }
  });
  const distribute = (axis: 0 | 1) => apply((d) => {
    const sel = d.objects.filter((o) => ids.has(o.id) && !o.locked).sort((a, b) => a.position[axis] - b.position[axis]);
    if (sel.length < 3) return;
    const a = sel[0].position[axis], b = sel[sel.length - 1].position[axis];
    sel.forEach((o, i) => { const p = [...o.position] as [number, number]; p[axis] = a + ((b - a) * i) / (sel.length - 1); o.position = p; });
  });
  const seats = objs.reduce((s, o) => s + o.seats, 0);
  const others = selection.length - objs.length;
  return (
    <div className="ed-insp">
      <Head icon={<LayersIcon />} title={`${selection.length} selected`}
        sub={`${objs.length} item${objs.length === 1 ? "" : "s"} · ${seats} seat${seats === 1 ? "" : "s"}${others > 0 ? ` · ${others} other element${others === 1 ? "" : "s"}` : ""}`} />
      {objs.length > 1 && (
        <Sec title="Line up">
          <div className="ed-iconrow" role="group" aria-label="Align">
            {ALIGN.map(({ mode, label, icon: Icon }) => (
              <Tip key={mode} content={<TipText title={label} />}>
                <button type="button" className="btn icon sm" aria-label={label} onClick={() => align(mode)}><Icon /></button>
              </Tip>
            ))}
            <span className="toolsep" />
            <Tip content={<TipText title="Spread evenly side to side" hint="Needs three or more items" />}>
              <button type="button" className="btn icon sm" aria-label="Spread evenly side to side" disabled={objs.length < 3} onClick={() => distribute(0)}><AlignHorizontalDistributeCenter /></button>
            </Tip>
            <Tip content={<TipText title="Spread evenly top to bottom" hint="Needs three or more items" />}>
              <button type="button" className="btn icon sm" aria-label="Spread evenly top to bottom" disabled={objs.length < 3} onClick={() => distribute(1)}><AlignVerticalDistributeCenter /></button>
            </Tip>
          </div>
        </Sec>
      )}
      <div className="ed-actions">
        <button type="button" className="btn sm" onClick={() => apply((d) => { for (const o of d.objects) if (ids.has(o.id)) o.locked = true; })}><Lock />Lock all</button>
        {objs.length === 1 && <button type="button" className="btn sm" onClick={onArray}><Grid3x3 />Repeat…</button>}
        <button type="button" className="btn sm danger" onClick={() => { apply((d) => { d.objects = d.objects.filter((o) => !ids.has(o.id) || o.locked); }); select([]); }}>
          <Trash2 />Delete selected
        </button>
      </div>
    </div>
  );
}

function LayoutSettings({ layout }: { layout: Layout }) {
  const { apply } = useEditor();
  const c = layout.constraints;
  const set = (fn: (c: ConstraintConfig) => void) => apply((d) => fn(d.constraints));
  return (
    <div className="ed-insp">
      <div className="ed-empty-sel">
        <MousePointer2 aria-hidden="true" />
        <span>Select something on the plan to edit it, or tune the planning rules for this option below.</span>
      </div>
      <Sec title="Planning rules">
        <div className="ed-grid2">
          <Field label="Min aisle (m)"><NumberInput value={c.min_aisle} min={0} max={10} onCommit={(v) => set((x) => { x.min_aisle = v; })} /></Field>
          <Field label="Wheelchair (m)"><NumberInput value={c.wheelchair_width} min={0.6} max={3} onCommit={(v) => set((x) => { x.wheelchair_width = v; })} /></Field>
          <Field label="Door clearance"><NumberInput value={c.door_clearance} min={0} max={10} onCommit={(v) => set((x) => { x.door_clearance = v; })} /></Field>
          <Field label="Exit clearance"><NumberInput value={c.exit_clearance} min={0} max={10} onCommit={(v) => set((x) => { x.exit_clearance = v; })} /></Field>
          <Field label="Max capacity"><input type="number" min={1} value={c.max_capacity ?? ""} placeholder="No limit"
            onChange={(e) => set((x) => { x.max_capacity = e.target.value ? Math.max(1, Math.round(Number(e.target.value))) : null; })} /></Field>
          <Field label="Max exit distance"><NumberInput value={c.max_exit_distance ?? 45} min={1} max={500} onCommit={(v) => set((x) => { x.max_exit_distance = v; })} /></Field>
        </div>
        <Field label="Accessible seating share"><NumberInput value={c.min_accessible_share * 100} min={0} max={100} step={1} suffix="%" onCommit={(v) => set((x) => { x.min_accessible_share = v / 100; })} /></Field>
        <label className="row small ed-check"><input type="checkbox" checked={c.enforce_occupant_load} onChange={(e) => set((x) => { x.enforce_occupant_load = e.target.checked; })} />
          Enforce occupant load ({c.occupant_load_m2 ?? "–"} m² per person)</label>
      </Sec>
      <Sec title="Materials">
        <div className="ed-grid3">
          <Field label="Floor"><input type="color" value={layout.materials.floor} onChange={(e) => apply((d) => { d.materials.floor = e.target.value; })} /></Field>
          <Field label="Walls"><input type="color" value={layout.materials.walls} onChange={(e) => apply((d) => { d.materials.walls = e.target.value; })} /></Field>
        </div>
      </Sec>
      <Sec title="Levels" aside={<span className="xsmall muted">{layout.levels.length} level{layout.levels.length === 1 ? "" : "s"}</span>}>
        <button type="button" className="btn sm" onClick={() => apply((d) => { d.levels.push({ id: uid("L"), name: `Level ${d.levels.length}`, elevation: d.levels.length * 3.5, height: 3 }); })}>
          <Plus />Add a level
        </button>
      </Sec>
    </div>
  );
}
