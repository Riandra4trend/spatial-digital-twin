import { Html, Line } from "@react-three/drei";
import type { ThreeEvent } from "@react-three/fiber";
import { memo, useMemo } from "react";
import * as THREE from "three";

import type { HeatGrid, Layout, LayoutObject, LibraryItem, Vec2, Violation, Wall } from "../api/types";
import { openingInterval, wallFrame } from "../lib/geometry";
import { heatRgba, useVizPalette } from "../theme/vizPalette";
import { OBJECT_FALLBACK, ZONE_COLORS } from "./colors";
import { planShape, toThree } from "./coords";
import { ObjectModel } from "./models";

export { OBJECT_FALLBACK, ZONE_COLORS } from "./colors";

function Floor({ layout, color }: { layout: Layout; color: string }) {
  const shapes = useMemo(() => layout.rooms.filter((r) => r.polygon.length >= 3).map((r) => planShape(r.polygon)), [layout.rooms]);
  if (!shapes.length) {
    return (
      <mesh rotation={[-Math.PI / 2, 0, 0]} receiveShadow position={[0, -0.01, 0]}>
        <planeGeometry args={[200, 200]} />
        <meshStandardMaterial color={color} />
      </mesh>
    );
  }
  return (
    <group>
      {shapes.map((s, i) => (
        <mesh key={i} rotation={[-Math.PI / 2, 0, 0]} receiveShadow>
          <shapeGeometry args={[s]} />
          <meshStandardMaterial color={color} side={THREE.DoubleSide} />
        </mesh>
      ))}
    </group>
  );
}

/** Wall split around its openings: full-height pieces, a header above doors, sill + header around windows. */
function WallMesh({ wall, layout, color, glassColor, cut }: { wall: Wall; layout: Layout; color: string; glassColor: string; cut: number | null }) {
  const parts = useMemo(() => {
    const f = wallFrame(wall);
    const ops = layout.openings.filter((o) => o.wall_id === wall.id)
      .map((o) => ({ o, iv: openingInterval(o, wall) })).sort((a, b) => a.iv[0] - b.iv[0]);
    const H = cut !== null ? Math.min(wall.height, cut) : wall.height;
    const out: { s0: number; s1: number; z0: number; z1: number }[] = [];
    let s = 0;
    for (const { o, iv } of ops) {
      if (iv[0] > s) out.push({ s0: s, s1: iv[0], z0: 0, z1: H });
      if (o.kind === "window") {
        out.push({ s0: iv[0], s1: iv[1], z0: 0, z1: Math.min(o.sill, H) });
        out.push({ s0: iv[0], s1: iv[1], z0: Math.min(o.sill + o.height, H), z1: H });
      } else {
        out.push({ s0: iv[0], s1: iv[1], z0: Math.min(o.height, H), z1: H });
      }
      s = Math.max(s, iv[1]);
    }
    if (s < f.L) out.push({ s0: s, s1: f.L, z0: 0, z1: H });
    return out.filter((p) => p.s1 - p.s0 > 1e-3 && p.z1 - p.z0 > 1e-3).map((p) => {
      const mid = f.at((p.s0 + p.s1) / 2);
      return { pos: toThree(mid[0], mid[1], (p.z0 + p.z1) / 2), len: p.s1 - p.s0, h: p.z1 - p.z0 };
    });
  }, [wall, layout.openings, cut]);
  const angle = Math.atan2(wall.b[1] - wall.a[1], wall.b[0] - wall.a[0]);
  const glass = wall.kind === "glass";
  return (
    <group>
      {parts.map((p, i) => (
        <mesh key={i} position={p.pos} rotation={[0, angle, 0]} castShadow receiveShadow>
          <boxGeometry args={[p.len, p.h, wall.thickness]} />
          <meshStandardMaterial color={glass ? glassColor : color} transparent={glass} opacity={glass ? 0.35 : 1} roughness={0.9} />
        </mesh>
      ))}
    </group>
  );
}

export const LayoutScene = memo(function LayoutScene({ layout, library, selection = [], violating, highlight = [], ghosted = false,
  cutHeight = null, showCeiling = false, showZones = true, onObjectClick, onObjectDown, diffColors }: {
  layout: Layout; library: Map<string, LibraryItem> | null; selection?: string[]; violating?: Set<string>; highlight?: string[];
  ghosted?: boolean; cutHeight?: number | null; showCeiling?: boolean; showZones?: boolean;
  onObjectClick?: (o: LayoutObject, e: ThreeEvent<MouseEvent>) => void; onObjectDown?: (o: LayoutObject, e: ThreeEvent<PointerEvent>) => void;
  diffColors?: Map<string, string>;
}) {
  const pal = useVizPalette();
  const sel = new Set(selection);
  const hi = new Set(highlight);
  const ceilingH = layout.levels[0]?.height ?? 3;
  return (
    <group>
      <Floor layout={layout} color={layout.materials.floor} />
      {layout.walls.map((w) => <WallMesh key={w.id} wall={w} layout={layout} color={layout.materials.walls} glassColor={pal.glass} cut={cutHeight} />)}
      {layout.columns.map((c) => (
        <mesh key={c.id} position={toThree(c.center[0], c.center[1], Math.min(c.height, cutHeight ?? c.height) / 2)} rotation={[0, c.rotation, 0]} castShadow>
          {c.shape === "round" ? <cylinderGeometry args={[c.size[0] / 2, c.size[0] / 2, Math.min(c.height, cutHeight ?? c.height), 20]} />
            : <boxGeometry args={[c.size[0], Math.min(c.height, cutHeight ?? c.height), c.size[1]]} />}
          <meshStandardMaterial color={layout.materials.walls} />
        </mesh>
      ))}
      {showZones && layout.zones.map((z) => z.polygon.length >= 3 && (
        <mesh key={z.id} rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.012, 0]}>
          <shapeGeometry args={[planShape(z.polygon)]} />
          <meshBasicMaterial color={z.color || ZONE_COLORS[z.kind] || ZONE_COLORS.other} transparent opacity={0.22} depthWrite={false} side={THREE.DoubleSide} />
        </mesh>
      ))}
      {layout.key_points.map((k) => (
        <group key={k.id} position={toThree(k.position[0], k.position[1], 0)}>
          <mesh position={[0, 0.9, 0]}><coneGeometry args={[0.12, 0.3, 12]} /><meshStandardMaterial color={pal.guide} /></mesh>
          <mesh position={[0, 0.45, 0]}><cylinderGeometry args={[0.015, 0.015, 0.9, 6]} /><meshStandardMaterial color={pal.guide} /></mesh>
        </group>
      ))}
      {layout.objects.map((o) => {
        const item = o.library_id ? library?.get(o.library_id) : undefined;
        const color = diffColors?.get(o.id) || o.material?.color || item?.color || OBJECT_FALLBACK;
        if (cutHeight !== null && o.elevation > cutHeight) return null;
        const isSel = sel.has(o.id), bad = violating?.has(o.id), lit = hi.has(o.id);
        return (
          <group key={o.id} position={toThree(o.position[0], o.position[1], o.elevation)} rotation={[0, o.rotation, 0]}
            onClick={onObjectClick ? (e) => { e.stopPropagation(); onObjectClick(o, e); } : undefined}
            onPointerDown={onObjectDown ? (e) => { e.stopPropagation(); onObjectDown(o, e); } : undefined}>
            <group visible={!ghosted}><ObjectModel obj={o} model={item?.model || "box"} color={color} attributes={item?.attributes} /></group>
            {(isSel || bad || lit || ghosted) && (
              <mesh position={[0, o.size[2] / 2, 0]}>
                <boxGeometry args={[o.size[0] + 0.04, o.size[2] + 0.04, o.size[1] + 0.04]} />
                <meshBasicMaterial color={ghosted ? (diffColors?.get(o.id) || pal.diff.ghost) : isSel ? pal.sel : bad ? pal.danger : pal.warning}
                  wireframe={!ghosted} transparent opacity={ghosted ? 0.25 : 1} depthWrite={!ghosted} />
              </mesh>
            )}
          </group>
        );
      })}
      {showCeiling && layout.rooms.map((r) => (
        <mesh key={`c${r.id}`} rotation={[Math.PI / 2, 0, 0]} position={[0, r.ceiling_height || ceilingH, 0]}>
          <shapeGeometry args={[planShape(r.polygon.map(([x, y]) => [x, -y] as Vec2))]} />
          <meshStandardMaterial color={layout.materials.ceiling} side={THREE.DoubleSide} />
        </mesh>
      ))}
    </group>
  );
});

export function RouteLines({ routes }: { routes: { path: Vec2[] | null; name: string }[] }) {
  const pal = useVizPalette();
  return (
    <group>
      {routes.filter((r) => r.path && r.path.length > 1).map((r, i) => (
        <Line key={i} points={r.path!.map(([x, y]) => toThree(x, y, 0.05))} color={pal.routes[i % pal.routes.length]} lineWidth={3} dashed dashSize={0.3} gapSize={0.15} />
      ))}
    </group>
  );
}

export function ViolationPins({ violations, onPick }: { violations: Violation[]; onPick?: (v: Violation) => void }) {
  const pal = useVizPalette();
  return (
    <group>
      {violations.filter((v) => v.location).slice(0, 200).map((v) => (
        <group key={v.id} position={toThree(v.location![0], v.location![1], 0)}>
          <mesh position={[0, 0.05, 0]} onClick={(e) => { e.stopPropagation(); onPick?.(v); }}>
            <cylinderGeometry args={[0.18, 0.18, 0.04, 16]} />
            <meshBasicMaterial color={v.severity === "error" ? pal.danger : v.severity === "warning" ? pal.warning : pal.info} transparent opacity={0.8} />
          </mesh>
          {v.geometry?.map((g, i) => <Line key={i} points={g.map(([x, y]) => toThree(x, y, 0.06))} color={v.severity === "error" ? pal.danger : pal.warning} lineWidth={2} />)}
        </group>
      ))}
    </group>
  );
}

/** A heat grid (values per cell) drawn on the floor as a coloured texture. */
export function HeatLayer({ heat, opacity = 0.65 }: { heat: HeatGrid; opacity?: number }) {
  const tex = useMemo(() => {
    const { cols, rows, values } = heat;
    const max = heat.max ?? Math.max(1e-6, ...values);
    const data = new Uint8Array(cols * rows * 4);
    for (let i = 0; i < cols * rows; i++) {
      const [r, g, b, a] = heatRgba(values[i] / max); // same ramp as the 2D plan
      data.set([r, g, b, Math.round(a * 255)], i * 4);
    }
    const tx = new THREE.DataTexture(data, cols, rows, THREE.RGBAFormat);
    tx.magFilter = THREE.NearestFilter;
    tx.needsUpdate = true;
    return tx;
  }, [heat]);
  const w = heat.cols * heat.cell, h = heat.rows * heat.cell;
  const c = toThree(heat.origin[0] + w / 2, heat.origin[1] + h / 2, 0.03);
  return (
    <mesh position={c} rotation={[-Math.PI / 2, 0, 0]}>
      <planeGeometry args={[w, h]} />
      <meshBasicMaterial map={tex} transparent opacity={opacity} depthWrite={false} />
    </mesh>
  );
}

export function MeasureLines({ items }: { items: { id: string; kind: string; points: [number, number, number][]; value: number }[] }) {
  const pal = useVizPalette();
  return (
    <group>
      {items.map((m) => {
        const pts = m.points.map(([x, y, z]) => toThree(x, y, z + 0.02));
        if (pts.length < 2) return null;
        const closed = m.kind === "area" ? [...pts, pts[0]] : pts;
        const mid = pts.reduce((a, p) => [a[0] + p[0] / pts.length, a[1] + p[1] / pts.length, a[2] + p[2] / pts.length], [0, 0, 0]);
        return (
          <group key={m.id}>
            <Line points={closed} color={pal.measure} lineWidth={2.5} />
            <Html position={mid as [number, number, number]} center style={{ pointerEvents: "none" }}>
              <span className="badge info">{m.kind === "area" ? `${m.value.toFixed(2)} m²` : `${m.value.toFixed(2)} m`}</span>
            </Html>
          </group>
        );
      })}
    </group>
  );
}
