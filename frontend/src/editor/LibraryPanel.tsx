import { MousePointerClick, Plus, Search, Users, X } from "lucide-react";
import { useMemo, useState } from "react";

import { api } from "../api/client";
import type { LibraryItem, SpaceType } from "../api/types";
import { ErrorBox, Field, Modal, Segmented } from "../components/ui";
import { SPACE_TYPE_LABEL } from "../lib/format";
import { useLibrary } from "../lib/hooks";
import { useEditor } from "../store/editor";
import { toast } from "../store/toast";
import { sentence } from "./editorModel";
import { PanelSkeleton } from "./Panels";

const dims = (it: LibraryItem) => `${it.size[0].toFixed(2)} × ${it.size[1].toFixed(2)} m`;

export function LibraryPanel({ spaceType }: { spaceType: SpaceType }) {
  const [scope, setScope] = useState<"space" | "all">("space");
  const lib = useLibrary(scope === "space" ? spaceType : undefined);
  const tool = useEditor((s) => s.tool);
  const placing = useEditor((s) => s.placing);
  const setTool = useEditor((s) => s.setTool);
  const [q, setQ] = useState("");
  const [custom, setCustom] = useState(false);
  const groups = useMemo(() => {
    const out = new Map<string, LibraryItem[]>();
    const needle = q.trim().toLowerCase();
    for (const it of lib.data || []) {
      if (needle && !`${it.name} ${it.category} ${it.tags.join(" ")}`.toLowerCase().includes(needle)) continue;
      out.set(it.category, [...(out.get(it.category) || []), it]);
    }
    return [...out.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [lib.data, q]);
  const count = groups.reduce((n, [, items]) => n + items.length, 0);
  const active = tool === "place" ? placing : null;
  return (
    <div className="ed-lib-panel">
      <div className="ed-lib-head">
        <div className="ed-lib-title"><h3>Library</h3>{lib.data && <span className="xsmall muted">{count} item{count === 1 ? "" : "s"}</span>}</div>
        <div className="input-icon">
          <Search />
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search the library" aria-label="Search the library" />
        </div>
        <Segmented label="Which items" value={scope} onChange={setScope}
          options={[{ id: "space", label: SPACE_TYPE_LABEL[spaceType] ?? "This space" }, { id: "all", label: "Everything" }]} />
      </div>
      {active && (
        <div className="info-box small ed-placing" role="status">
          <MousePointerClick className="box-icon" />
          <span className="grow">Placing <b>{active.name}</b>. Click the plan to drop it · <kbd>R</kbd> rotates.</span>
          <button type="button" className="btn ghost icon sm" aria-label="Stop placing" title="Stop placing" onClick={() => setTool("select")}><X /></button>
        </div>
      )}
      <div className="ed-lib-list">
        <ErrorBox error={lib.error} retry={lib.reload} />
        {lib.loading && !lib.data && <PanelSkeleton rows={6} />}
        {lib.data && count === 0 && <p className="small muted ed-lib-none">Nothing matches “{q.trim()}”. Try another word, or show everything.</p>}
        {groups.map(([cat, items]) => (
          <section key={cat} className="ed-lib-group" aria-label={sentence(cat)}>
            <div className="ed-lib-cat">{sentence(cat)}</div>
            {items.map((it) => {
              const on = active?.id === it.id;
              return (
                <button key={it.id} type="button" className={on ? "lib-item active" : "lib-item"} aria-pressed={on}
                  title={`${it.name} · ${dims(it)}${it.seats ? ` · ${it.seats} seats` : ""}`}
                  onClick={() => (on ? setTool("select") : setTool("place", it))}>
                  <span className="swatch" style={{ background: it.color }} aria-hidden="true" />
                  <span className="grow ed-lib-name">
                    <span className="truncate">{it.name}</span>
                    <span className="ed-lib-dims">{dims(it)}</span>
                  </span>
                  {it.seats > 0 && <span className="badge ed-seats" aria-label={`${it.seats} seats`}><Users />{it.seats}</span>}
                </button>
              );
            })}
          </section>
        ))}
      </div>
      <div className="ed-lib-foot">
        <button type="button" className="btn sm ghost" onClick={() => setCustom(true)}><Plus />Custom object by size</button>
      </div>
      {custom && <CustomItemDialog spaceType={spaceType} onClose={() => setCustom(false)} onCreated={(it) => setTool("place", it)} />}
    </div>
  );
}

const CATEGORIES = ["other", "table", "chair", "sofa", "counter", "shelf", "rack", "display", "stage", "screen", "decor", "machine", "floor_finish"];

function CustomItemDialog({ spaceType, onClose, onCreated }: { spaceType: SpaceType; onClose: () => void; onCreated: (it: LibraryItem) => void }) {
  const [name, setName] = useState("");
  const [w, setW] = useState(1), [d, setD] = useState(1), [h, setH] = useState(1);
  const [seats, setSeats] = useState(0);
  const [category, setCategory] = useState("other");
  const [round, setRound] = useState(false);
  const [color, setColor] = useState("#C9A27E");
  const [busy, setBusy] = useState(false);
  const valid = name.trim() && [w, d, h].every((v) => Number.isFinite(v) && v > 0 && v <= 100);
  const save = async () => {
    setBusy(true);
    try {
      const size: [number, number, number] = [w, d, h];
      const r = await api.post<{ id: string; name: string }>("/library/custom", {
        name: name.trim(), size, seats, category, shape: round ? "round" : "box", space_types: [spaceType], color,
      });
      onCreated({ id: r.id, name: r.name, category, space_types: [spaceType], size, shape: round ? "round" : "box", seats: Math.max(0, seats),
        model: "box", color, resizable: true, tags: [], attributes: {} });
      toast.success(`“${r.name}” added — click the plan to place it`);
      onClose();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title="Custom object" size="sm" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={!valid || busy} onClick={save}>{busy ? <span className="spin" /> : <Plus />}Add and place</button>
    </>}>
      <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Coffee cart" autoFocus /></Field>
      <div className="ed-grid3">
        <Field label="Width (m)"><input type="number" step={0.05} min={0.05} value={w} onChange={(e) => setW(Number(e.target.value))} /></Field>
        <Field label="Depth (m)"><input type="number" step={0.05} min={0.05} value={d} onChange={(e) => setD(Number(e.target.value))} /></Field>
        <Field label="Height (m)"><input type="number" step={0.05} min={0.01} value={h} onChange={(e) => setH(Number(e.target.value))} /></Field>
      </div>
      <div className="ed-grid3">
        <Field label="Category"><select value={category} onChange={(e) => setCategory(e.target.value)}>
          {CATEGORIES.map((c) => <option key={c} value={c}>{sentence(c)}</option>)}
        </select></Field>
        <Field label="Seats"><input type="number" min={0} value={seats} onChange={(e) => setSeats(Number(e.target.value))} /></Field>
        <Field label="Colour"><input type="color" value={color} onChange={(e) => setColor(e.target.value)} /></Field>
      </div>
      <label className="row small"><input type="checkbox" checked={round} onChange={(e) => setRound(e.target.checked)} />Round footprint</label>
    </Modal>
  );
}
