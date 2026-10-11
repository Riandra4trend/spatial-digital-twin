// Procedural low-poly furniture per library ``model`` key. Local frame: plan x → three x, plan y → three -z,
// height → three y, origin at the footprint centre on the floor. Objects face local +y (three -z).
import { memo, type ReactElement } from "react";

import type { LayoutObject } from "../api/types";

type Size = [number, number, number];
interface MP { size: Size; color: string; attributes?: Record<string, unknown>; seats?: number }

const DARK = "#3b3f45";
const WOOD = "#9b7653";
const METAL = "#8a9099";

function Box({ p, s, c, o = 1 }: { p: [number, number, number]; s: [number, number, number]; c: string; o?: number }) {
  // p = plan-local centre (x, y, z), s = plan-local size (w, d, h)
  return (
    <mesh position={[p[0], p[2], -p[1]]} castShadow receiveShadow>
      <boxGeometry args={[s[0], s[2], s[1]]} />
      <meshStandardMaterial color={c} transparent={o < 1} opacity={o} roughness={0.75} />
    </mesh>
  );
}

function Cyl({ p, r, h, c, o = 1, seg = 20 }: { p: [number, number, number]; r: number; h: number; c: string; o?: number; seg?: number }) {
  return (
    <mesh position={[p[0], p[2], -p[1]]} castShadow receiveShadow>
      <cylinderGeometry args={[r, r, h, seg]} />
      <meshStandardMaterial color={c} transparent={o < 1} opacity={o} roughness={0.7} />
    </mesh>
  );
}

/** A chair at plan-local (x, y) facing direction ``rot`` (local +y rotated). */
function Chair({ x, y, rot, color, h = 0.85 }: { x: number; y: number; rot: number; color: string; h?: number }) {
  return (
    <group position={[x, 0, -y]} rotation={[0, rot, 0]}>
      <Box p={[0, 0, 0.44]} s={[0.42, 0.42, 0.05]} c={color} />
      <Box p={[0, -0.19, 0.44 + (h - 0.44) / 2]} s={[0.42, 0.04, h - 0.44]} c={color} />
      <Box p={[0, 0, 0.21]} s={[0.36, 0.36, 0.42]} c={DARK} o={0.35} />
    </group>
  );
}

function TableTop({ w, d, h, c, round }: { w: number; d: number; h: number; c: string; round?: boolean }) {
  return round ? (
    <group>
      <mesh position={[0, h - 0.02, 0]} castShadow receiveShadow scale={[1, 1, d / w]}>
        <cylinderGeometry args={[w / 2, w / 2, 0.04, 32]} />
        <meshStandardMaterial color={c} roughness={0.6} />
      </mesh>
      <Cyl p={[0, 0, (h - 0.04) / 2]} r={0.05} h={h - 0.04} c={DARK} />
    </group>
  ) : (
    <group>
      <Box p={[0, 0, h - 0.02]} s={[w, d, 0.04]} c={c} />
      {[[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sy], i) => (
        <Box key={i} p={[sx * (w / 2 - 0.05), sy * (d / 2 - 0.05), (h - 0.04) / 2]} s={[0.05, 0.05, h - 0.04]} c={DARK} />
      ))}
    </group>
  );
}

function TableSetRect({ size: [w, d, h], color, attributes, seats = 0 }: MP) {
  const t = (attributes?.table as number[]) || [Math.max(w - 0.9, 0.6), Math.max(d - 0.9, 0.6)];
  const chairs = (attributes?.chairs as number[]) || [Math.ceil(seats / 2), 0, Math.floor(seats / 2), 0];
  const items: ReactElement[] = [];
  const [nb, nr, nt, nl] = chairs;
  const inset = 0.25;
  for (let k = 0; k < nb; k++) items.push(<Chair key={`b${k}`} x={((k + 0.5) / nb - 0.5) * t[0]} y={-d / 2 + inset} rot={0} color={WOOD} />);
  for (let k = 0; k < nt; k++) items.push(<Chair key={`t${k}`} x={((k + 0.5) / nt - 0.5) * t[0]} y={d / 2 - inset} rot={Math.PI} color={WOOD} />);
  for (let k = 0; k < nr; k++) items.push(<Chair key={`r${k}`} x={w / 2 - inset} y={((k + 0.5) / nr - 0.5) * t[1]} rot={Math.PI / 2} color={WOOD} />);
  for (let k = 0; k < nl; k++) items.push(<Chair key={`l${k}`} x={-w / 2 + inset} y={((k + 0.5) / nl - 0.5) * t[1]} rot={-Math.PI / 2} color={WOOD} />);
  return <group><TableTop w={t[0]} d={t[1]} h={h} c={color} />{items}</group>;
}

function TableSetRound({ size: [w, d, h], color, attributes, seats = 0 }: MP) {
  const t = (attributes?.table as number[]) || [Math.max(w - 0.9, 0.6), Math.max(d - 0.9, 0.6)];
  const r = Math.min(w, d) / 2 - 0.25;
  return (
    <group>
      <TableTop w={t[0]} d={t[1]} h={h} c={color} round />
      {Array.from({ length: seats }, (_, i) => {
        const a = (2 * Math.PI * i) / Math.max(seats, 1);
        return <Chair key={i} x={r * Math.cos(a)} y={r * Math.sin(a)} rot={a + Math.PI / 2} color={WOOD} />;
      })}
    </group>
  );
}

function Shelf({ size: [w, d, h], color, attributes }: MP) {
  const levels = Number(attributes?.levels ?? 5);
  return (
    <group>
      <Box p={[-w / 2 + 0.02, 0, h / 2]} s={[0.04, d, h]} c={METAL} />
      <Box p={[w / 2 - 0.02, 0, h / 2]} s={[0.04, d, h]} c={METAL} />
      {attributes?.double_sided ? <Box p={[0, 0, h / 2]} s={[w, 0.03, h]} c={METAL} /> : <Box p={[0, -d / 2 + 0.01, h / 2]} s={[w, 0.02, h]} c={METAL} />}
      {Array.from({ length: levels }, (_, i) => <Box key={i} p={[0, 0, 0.1 + (i * (h - 0.15)) / Math.max(levels - 1, 1)]} s={[w - 0.08, d, 0.03]} c={color} />)}
      {Array.from({ length: Math.max(levels - 1, 0) }, (_, i) => (
        <Box key={`g${i}`} p={[0, 0, 0.1 + (i * (h - 0.15)) / Math.max(levels - 1, 1) + 0.12]} s={[w - 0.12, d * 0.85, 0.2]} c={["#c86b5b", "#5b8fc8", "#d9b64e", "#6aa86a"][i % 4]} />
      ))}
    </group>
  );
}

function Rack({ size: [w, d, h], color, attributes }: MP) {
  const levels = Number(attributes?.levels ?? 3);
  const posts = [[-w / 2, -d / 2], [w / 2, -d / 2], [w / 2, d / 2], [-w / 2, d / 2]];
  return (
    <group>
      {posts.map(([x, y], i) => <Box key={i} p={[x + Math.sign(-x) * 0.04, y + Math.sign(-y) * 0.04, h / 2]} s={[0.08, 0.08, h]} c="#1f5fae" />)}
      {Array.from({ length: levels }, (_, i) => {
        const z = 0.15 + (i * (h - 0.4)) / Math.max(levels, 1);
        return (
          <group key={i}>
            <Box p={[0, -d / 2 + 0.05, z]} s={[w, 0.08, 0.1]} c={color} />
            <Box p={[0, d / 2 - 0.05, z]} s={[w, 0.08, 0.1]} c={color} />
            {i < levels && <Box p={[0, 0, z + 0.65]} s={[w * 0.85, d * 0.85, 1.1]} c="#b58e5a" o={0.9} />}
          </group>
        );
      })}
    </group>
  );
}

function Sofa({ size: [w, d, h], color }: MP) {
  return (
    <group>
      <Box p={[0, 0.05, 0.22]} s={[w, d - 0.1, 0.44]} c={color} />
      <Box p={[0, -d / 2 + 0.1, h / 2]} s={[w, 0.2, h]} c={color} />
      <Box p={[-w / 2 + 0.08, 0, 0.32]} s={[0.16, d, 0.64]} c={color} />
      <Box p={[w / 2 - 0.08, 0, 0.32]} s={[0.16, d, 0.64]} c={color} />
    </group>
  );
}

function Generic({ model, size, color, attributes, seats }: MP & { model: string }) {
  const [w, d, h] = size;
  switch (model) {
    case "table_set_rect": case "bench_desk": return <TableSetRect size={size} color={color} attributes={attributes} seats={seats} />;
    case "table_set_round": return <TableSetRound size={size} color={color} attributes={attributes} seats={seats} />;
    case "table_rect": return <TableTop w={w} d={d} h={h} c={color} />;
    case "table_round": return <TableTop w={w} d={d} h={h} c={color} round />;
    case "chair": return <Chair x={0} y={0} rot={0} color={color} h={h} />;
    case "stool": return <group><Cyl p={[0, 0, h - 0.03]} r={w / 2} h={0.06} c={color} /><Cyl p={[0, 0, (h - 0.06) / 2]} r={0.03} h={h - 0.06} c={METAL} /></group>;
    case "chair_row": {
      const n = Number(attributes?.chairs ?? Math.max(1, Math.round(w / 0.5)));
      return <group>{Array.from({ length: n }, (_, i) => <Chair key={i} x={((i + 0.5) / n - 0.5) * w} y={0} rot={0} color={color} h={h} />)}</group>;
    }
    case "sofa": return <Sofa size={size} color={color} />;
    case "lounge_set": return (
      <group>
        <group position={[0, 0, -(-d / 2 + 0.45)]}><Sofa size={[w * 0.8, 0.9, h]} color={color} /></group>
        <Box p={[0, 0.1, 0.22]} s={[w * 0.45, 0.6, 0.44]} c={WOOD} />
      </group>
    );
    case "booth": return (
      <group>
        <Box p={[0, -d / 2 + 0.25, 0.25]} s={[w, 0.5, 0.5]} c={color} /><Box p={[0, -d / 2 + 0.05, h / 2]} s={[w, 0.1, h]} c={color} />
        <Box p={[0, d / 2 - 0.25, 0.25]} s={[w, 0.5, 0.5]} c={color} /><Box p={[0, d / 2 - 0.05, h / 2]} s={[w, 0.1, h]} c={color} />
        <TableTop w={w * 0.9} d={Math.max(d - 1.1, 0.5)} h={0.75} c={WOOD} />
      </group>
    );
    case "counter": return <group><Box p={[0, 0, (h - 0.04) / 2]} s={[w, d, h - 0.04]} c={color} /><Box p={[0, 0, h - 0.02]} s={[w + 0.04, d + 0.04, 0.04]} c={DARK} /></group>;
    case "display_case": return <group><Box p={[0, 0, h * 0.35]} s={[w, d, h * 0.7]} c={color} /><Box p={[0, 0, h * 0.85]} s={[w, d, h * 0.3]} c="#cfe8ff" o={0.35} /></group>;
    case "fridge": return <group><Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} /><Box p={[0, d / 2 - 0.01, h / 2]} s={[w * 0.9, 0.02, h * 0.85]} c="#9ecbff" o={0.5} /></group>;
    case "shelf": return <Shelf size={size} color={color} attributes={attributes} />;
    case "rack": return <Rack size={size} color={color} attributes={attributes} />;
    case "pallet": return <Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} />;
    case "pallet_loaded": return <group><Box p={[0, 0, 0.07]} s={[w, d, 0.14]} c="#c8a165" /><Box p={[0, 0, 0.14 + (h - 0.14) / 2]} s={[w * 0.95, d * 0.95, h - 0.14]} c={color} /></group>;
    case "conveyor": return <group><Box p={[0, 0, h - 0.05]} s={[w, d, 0.1]} c={DARK} /><Box p={[0, 0, (h - 0.1) / 2]} s={[w * 0.98, d * 0.4, h - 0.1]} c={color} o={0.6} /></group>;
    case "stage": return <group><Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} /><Box p={[0, d / 2 - 0.01, h / 2]} s={[w, 0.02, h]} c="#1a1a1a" /></group>;
    case "pelaminan": return (
      <group>
        <Box p={[0, 0, 0.3]} s={[w, d, 0.6]} c="#7a1f2b" />
        <Box p={[0, -d / 2 + 0.15, h / 2]} s={[w, 0.3, h]} c={color} />
        <group position={[0, 0.6, 0]}><Sofa size={[2.0, 0.9, 0.85]} color="#f2e6c9" /></group>
      </group>
    );
    case "dance_floor": return <Box p={[0, 0, 0.01]} s={[w, d, 0.02]} c={color} />;
    case "floor_marking": return <Box p={[0, 0, 0.005]} s={[w, d, 0.01]} c={color} o={0.7} />;
    case "backdrop": return <Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} />;
    case "screen": return <group><Box p={[0, 0, h * 0.6]} s={[w, 0.05, h * 0.6]} c={color} /><Box p={[0, 0, h * 0.15]} s={[0.06, d, h * 0.3]} c={DARK} /></group>;
    case "desk_set": return <group><group position={[0, 0, -0.3]}><TableTop w={w} d={0.7} h={h} c={color} /></group><Chair x={0} y={-0.25} rot={0} color={DARK} /></group>;
    case "cabinet": return <Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} />;
    case "booth_pod": return <group><Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} o={0.85} /><Box p={[0, d / 2, h / 2]} s={[w * 0.6, 0.02, h * 0.8]} c="#bfe3ff" o={0.5} /></group>;
    case "plant": return <group><Cyl p={[0, 0, 0.2]} r={w / 2.6} h={0.4} c="#8d6e63" /><mesh position={[0, 0.4 + (h - 0.4) / 2, 0]}><sphereGeometry args={[Math.min(w, h - 0.4) / 2 + 0.05, 12, 10]} /><meshStandardMaterial color={color} /></mesh></group>;
    case "bin": return <Cyl p={[0, 0, h / 2]} r={w / 2} h={h} c={color} />;
    case "kiosk": return <group><Box p={[0, 0, h * 0.35]} s={[w * 0.8, d * 0.8, h * 0.7]} c={color} /><Box p={[0, 0.05, h * 0.82]} s={[w, 0.06, h * 0.32]} c="#1b2a3a" /></group>;
    case "mannequin": return <group><Cyl p={[0, 0, h * 0.42]} r={0.16} h={h * 0.84} c={color} /><mesh position={[0, h * 0.92, 0]}><sphereGeometry args={[0.11, 12, 10]} /><meshStandardMaterial color={color} /></mesh></group>;
    case "clothing_rack": return <group><Box p={[0, 0, h - 0.03]} s={[w, 0.03, 0.03]} c={METAL} /><Box p={[-w / 2, 0, h / 2]} s={[0.03, d, h]} c={METAL} /><Box p={[w / 2, 0, h / 2]} s={[0.03, d, h]} c={METAL} /><Box p={[0, 0, h * 0.55]} s={[w * 0.9, d * 0.6, h * 0.8]} c="#7e57c2" o={0.55} /></group>;
    case "gate": return <Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} />;
    case "stanchion": return <group><Cyl p={[-w / 2 + 0.03, 0, h / 2]} r={0.03} h={h} c={METAL} /><Cyl p={[w / 2 - 0.03, 0, h / 2]} r={0.03} h={h} c={METAL} /><Box p={[0, 0, h - 0.08]} s={[w, 0.02, 0.05]} c="#b71c1c" /></group>;
    case "car": return <group><Box p={[0, 0, 0.45]} s={[w, d, 0.6]} c={color} /><Box p={[-w * 0.05, 0, 1.05]} s={[w * 0.5, d * 0.85, 0.55]} c="#455a64" o={0.85} /></group>;
    default: return <Box p={[0, 0, h / 2]} s={[w, d, h]} c={color} />;
  }
}

export const ObjectModel = memo(function ObjectModel({ obj, model, color, attributes }: {
  obj: LayoutObject; model: string; color: string; attributes?: Record<string, unknown>;
}) {
  if (obj.scan_block || obj.category === "scan_block") {
    const [w, d, h] = obj.size;
    return <Box p={[0, 0, h / 2]} s={[w, d, h]} c={obj.scan_block?.color || color} o={0.55} />;
  }
  return <Generic model={model} size={obj.size} color={color} attributes={{ ...attributes, ...(obj.attributes || {}) }} seats={obj.seats} />;
});
