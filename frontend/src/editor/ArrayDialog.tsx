import { Grid3x3, Rainbow } from "lucide-react";
import { useState } from "react";

import type { LayoutObject } from "../api/types";
import { Field, Modal, Segmented } from "../components/ui";
import { normAngle, uid } from "../lib/geometry";
import { useEditor } from "../store/editor";
import { sentence } from "./editorModel";

/** Place N copies of the selected object in a grid or on an arc (DT-FR-32). Spacing = clear gap between items. */
export function ArrayDialog({ template, onClose }: { template: LayoutObject; onClose: () => void }) {
  const { apply, select } = useEditor();
  const [mode, setMode] = useState<"grid" | "arc">("grid");
  const [count, setCount] = useState(12);
  const [cols, setCols] = useState(4);
  const [gapX, setGapX] = useState(1.5);
  const [gapY, setGapY] = useState(1.5);
  const [radius, setRadius] = useState(6);
  const [sweep, setSweep] = useState(180);
  const [face, setFace] = useState(true);
  const n = Math.max(2, Math.min(500, Math.round(Number.isFinite(count) ? count : 2)));
  const make = () => {
    const group = uid("grp");
    const out: LayoutObject[] = [];
    const [w, d] = template.size;
    const r = template.rotation;
    if (mode === "grid") {
      const c = Math.max(1, Math.round(cols));
      for (let k = 1; k < n; k++) {
        const i = Math.floor(k / c), j = k % c;
        const lx = j * (w + gapX), ly = -i * (d + gapY);
        out.push({ ...structuredClone(template), id: uid("obj"), group_id: group, source: "drawn", confidence: null,
          position: [template.position[0] + lx * Math.cos(r) - ly * Math.sin(r), template.position[1] + lx * Math.sin(r) + ly * Math.cos(r)] });
      }
    } else {
      // arc around a centre in front of the template (the template is the first item)
      const sw = (sweep * Math.PI) / 180;
      const facing = r + Math.PI / 2; // template faces local +y
      const centre: [number, number] = [template.position[0] + radius * Math.cos(facing), template.position[1] + radius * Math.sin(facing)];
      const a0 = Math.atan2(template.position[1] - centre[1], template.position[0] - centre[0]);
      const steps = Math.abs(sweep - 360) < 0.5 ? n : n - 1;
      for (let k = 1; k < n; k++) {
        const a = a0 + (sw * k) / Math.max(steps, 1); // sweep counter-clockwise from the template
        out.push({ ...structuredClone(template), id: uid("obj"), group_id: group, source: "drawn", confidence: null,
          position: [centre[0] + radius * Math.cos(a), centre[1] + radius * Math.sin(a)], rotation: face ? normAngle(a + Math.PI / 2) : r });
      }
    }
    apply((dl) => {
      const t = dl.objects.find((o) => o.id === template.id);
      if (t) t.group_id = group;
      dl.objects.push(...out);
    });
    select([template.id, ...out.map((o) => o.id)]);
    onClose();
  };
  return (
    <Modal title={`Repeat ${template.label || sentence(template.category).toLowerCase()}`} size="sm" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" onClick={make}>Create {n - 1} cop{n - 1 === 1 ? "y" : "ies"}</button>
    </>}>
      <Segmented label="Pattern" value={mode} onChange={setMode}
        options={[{ id: "grid", label: "Grid", icon: <Grid3x3 /> }, { id: "arc", label: "Arc", icon: <Rainbow /> }]} />
      <Field label="Total items" hint="Including the one you selected"><input type="number" min={2} max={500} value={count} onChange={(e) => setCount(Number(e.target.value))} /></Field>
      {mode === "grid" ? (
        <>
          <div className="ed-grid3">
            <Field label="Columns"><input type="number" min={1} max={100} value={cols} onChange={(e) => setCols(Number(e.target.value))} /></Field>
            <Field label="Gap across (m)"><input type="number" step={0.1} min={0} value={gapX} onChange={(e) => setGapX(Number(e.target.value))} /></Field>
            <Field label="Row gap (m)"><input type="number" step={0.1} min={0} value={gapY} onChange={(e) => setGapY(Number(e.target.value))} /></Field>
          </div>
          <p className="small muted">Rows extend behind the selected item, away from the way it faces. Gaps are the clear space between items.</p>
        </>
      ) : (
        <>
          <div className="ed-grid2">
            <Field label="Radius (m)"><input type="number" step={0.5} min={0.5} value={radius} onChange={(e) => setRadius(Number(e.target.value))} /></Field>
            <Field label="Sweep (°)"><input type="number" step={5} min={10} max={360} value={sweep} onChange={(e) => setSweep(Number(e.target.value))} /></Field>
          </div>
          <label className="row small"><input type="checkbox" checked={face} onChange={(e) => setFace(e.target.checked)} />Each item faces the centre</label>
        </>
      )}
    </Modal>
  );
}
