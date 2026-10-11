"""glTF 2.0 binary (GLB) export of a layout (DT-FR-70).

Pure numpy + struct writer, no 3D library needed. Geometry:

* floor slab per level (concave outlines and holes triangulated with constrained Delaunay),
* walls extruded from clean mitred outlines and split around openings (doors/passages: gap + header,
  windows: sill + header + glass pane), glass walls and railings with their own materials,
* columns, stairs (stepped), objects (boxes or elliptic cylinders) with real sizes and per-object pivots,
* optional translucent zone slabs and ceiling.

Plan coordinates (x, y, z-up, metres) map to glTF (y-up) as ``(x, y, z) -> (x, z, -y)``; plan rotations
(CCW about +z) become rotations about +y. Every node carries ``extras`` with the element id, type and, for
objects, category / library id / label so designers' tools keep the link back to the twin.
"""
from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from ..geometry.shapes import as_polygonal, plan_geometry, polygon_from_coords
from ..schemas.layout import Column, Layout, LayoutObject, Stair, Zone
from ._common import (
    COLUMN_COLOR, GLASS_COLOR, RAILING_COLOR, STAIR_COLOR, RGB, layout_name, level_height, levels_with_content,
    mix, object_color, object_display_name, object_type_name, parse_color, zone_color,
)
from ._walls import WallOutline, opening_void, resolve_outlines, subtract_intervals, wall_bands

__all__ = ["export_glb"]

GLB_MAGIC = 0x46546C67  # b"glTF"
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
ARRAY_BUFFER = 34962
ELEMENT_ARRAY_BUFFER = 34963
FLOAT = 5126
UNSIGNED_SHORT = 5123
UNSIGNED_INT = 5125
TRIANGLES = 4

FLOOR_THICKNESS = 0.05
CEILING_THICKNESS = 0.05
ZONE_BASE_Z = 0.006
ZONE_THICKNESS = 0.004
ZONE_ALPHA = 0.35
GLASS_ALPHA = 0.3
PANE_THICKNESS = 0.02
ROUND_SEGMENTS = 32

# --------------------------------------------------------------------------------------------------------------
# mesh building (plan coordinates, z up)
# --------------------------------------------------------------------------------------------------------------


class _MeshData:
    """Triangle soup with per-vertex normals, accumulated in plan coordinates."""

    def __init__(self) -> None:
        self._pos: list[np.ndarray] = []
        self._nrm: list[np.ndarray] = []
        self._idx: list[np.ndarray] = []
        self._n = 0

    @property
    def empty(self) -> bool:
        return self._n == 0

    @property
    def vertex_count(self) -> int:
        return self._n

    def add(self, pos: np.ndarray, nrm: np.ndarray, tris: np.ndarray) -> None:
        if len(pos) == 0 or len(tris) == 0:
            return
        self._pos.append(np.asarray(pos, dtype=np.float64))
        self._nrm.append(np.asarray(nrm, dtype=np.float64))
        self._idx.append(np.asarray(tris, dtype=np.int64) + self._n)
        self._n += len(pos)

    def gltf_arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        pos = np.concatenate(self._pos)
        nrm = np.concatenate(self._nrm)
        idx = np.concatenate(self._idx).reshape(-1)
        # plan (x, y, z) -> glTF (x, z, -y)
        g_pos = np.column_stack([pos[:, 0], pos[:, 2], -pos[:, 1]]).astype(np.float32)
        g_nrm = np.column_stack([nrm[:, 0], nrm[:, 2], -nrm[:, 1]])
        lengths = np.linalg.norm(g_nrm, axis=1, keepdims=True)
        lengths[lengths < 1e-12] = 1.0
        g_nrm = (g_nrm / lengths).astype(np.float32)
        return g_pos, g_nrm, idx.astype(np.uint32)


def _ring_ccw(coords: np.ndarray) -> bool:
    x, y = coords[:, 0], coords[:, 1]
    return float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y)) > 0


def _is_convex(ring: np.ndarray) -> bool:
    d = np.roll(ring, -1, axis=0) - ring
    cross = d[:, 0] * np.roll(d[:, 1], -1) - d[:, 1] * np.roll(d[:, 0], -1)
    return bool(np.all(cross >= -1e-12))


def _triangulate(poly: Polygon) -> np.ndarray:
    """Counter-clockwise triangles ``(m, 3, 2)`` covering a polygon (concave outlines and holes supported)."""
    ext = np.asarray(poly.exterior.coords, dtype=np.float64)[:-1]
    if len(ext) < 3:
        return np.zeros((0, 3, 2))
    if not poly.interiors and _is_convex(ext if _ring_ccw(ext) else ext[::-1]):
        ring = ext if _ring_ccw(ext) else ext[::-1]
        tris = np.stack([np.repeat(ring[:1], len(ring) - 2, axis=0), ring[1:-1], ring[2:]], axis=1)
    else:
        if hasattr(shapely, "constrained_delaunay_triangles"):
            parts = shapely.get_parts(shapely.constrained_delaunay_triangles(poly))
        else:  # pragma: no cover - shapely < 2.1: unconstrained Delaunay filtered by the polygon
            parts = [t for t in shapely.get_parts(shapely.delaunay_triangles(poly))
                     if poly.contains(t.representative_point())]
        tris_l = [np.asarray(t.exterior.coords, dtype=np.float64)[:3] for t in parts if not t.is_empty]
        if not tris_l:
            return np.zeros((0, 3, 2))
        tris = np.stack(tris_l)
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    area2 = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    flip = area2 < 0
    tris[flip] = tris[flip][:, ::-1]
    return tris[np.abs(area2) > 1e-12]


def _polygons(g: Any) -> list[Polygon]:
    g = as_polygonal(g)
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [orient(g, 1.0)]
    return [orient(p, 1.0) for p in g.geoms if isinstance(p, Polygon) and not p.is_empty]


SideFilter = Callable[[np.ndarray, np.ndarray], Sequence[tuple[float, float]]]


def _prism(md: _MeshData, poly: Polygon, z0: float, z1: float, *, rot: tuple[float, float] | None = None,
           origin: tuple[float, float] = (0.0, 0.0), top: bool = True, bottom: bool = True, sides: bool = True,
           side_filter: SideFilter | None = None) -> None:
    """Extrude a polygon (local 2D coordinates) between ``z0`` and ``z1`` with flat per-face normals.

    ``rot`` = (cos, sin) and ``origin`` place local coordinates in the plan: ``p = origin + R @ local``.
    """
    if z1 - z0 <= 1e-6 or poly.is_empty or poly.area < 1e-10:
        return
    poly = orient(poly, 1.0)
    c, s = rot if rot is not None else (1.0, 0.0)
    ox, oy = origin

    def place(xy: np.ndarray) -> np.ndarray:
        return np.column_stack([ox + c * xy[:, 0] - s * xy[:, 1], oy + s * xy[:, 0] + c * xy[:, 1]])

    def place_dir(xy: np.ndarray) -> np.ndarray:
        return np.column_stack([c * xy[:, 0] - s * xy[:, 1], s * xy[:, 0] + c * xy[:, 1]])

    if top or bottom:
        tris = _triangulate(poly)
        if len(tris):
            flat = place(tris.reshape(-1, 2))
            m = len(tris)
            base = np.arange(m * 3).reshape(m, 3)
            if top:
                pos = np.column_stack([flat, np.full(len(flat), z1)])
                md.add(pos, np.tile([0.0, 0.0, 1.0], (len(flat), 1)), base)
            if bottom:
                pos = np.column_stack([flat, np.full(len(flat), z0)])
                md.add(pos, np.tile([0.0, 0.0, -1.0], (len(flat), 1)), base[:, ::-1])
    if not sides:
        return
    quads_p: list[np.ndarray] = []
    quads_n: list[np.ndarray] = []
    for ring in [poly.exterior, *poly.interiors]:
        pts = np.asarray(ring.coords, dtype=np.float64)
        for i in range(len(pts) - 1):
            p, q = pts[i], pts[i + 1]
            d = q - p
            length = math.hypot(d[0], d[1])
            if length < 1e-9:
                continue
            spans = [(z0, z1)] if side_filter is None else side_filter(p, q)
            n_local = np.array([[d[1] / length, -d[0] / length]])
            n_plan = place_dir(n_local)[0]
            pq = place(np.stack([p, q]))
            for za, zb in spans:
                if zb - za <= 1e-6:
                    continue
                quads_p.append(np.array([[*pq[0], za], [*pq[1], za], [*pq[1], zb], [*pq[0], zb]]))
                quads_n.append(np.tile([n_plan[0], n_plan[1], 0.0], (4, 1)))
    if quads_p:
        k = len(quads_p)
        base = np.arange(k)[:, None] * 4
        tris = np.concatenate([base + np.array([0, 1, 2]), base + np.array([0, 2, 3])], axis=0)
        md.add(np.concatenate(quads_p), np.concatenate(quads_n), tris)


def _cylinder(md: _MeshData, rx: float, ry: float, z0: float, z1: float, segments: int = ROUND_SEGMENTS) -> None:
    """Elliptic cylinder centred at the local origin: smooth side normals, flat caps."""
    if z1 - z0 <= 1e-6:
        return
    ang = np.linspace(0.0, 2.0 * math.pi, segments, endpoint=False)
    ring = np.column_stack([rx * np.cos(ang), ry * np.sin(ang)])
    nrm = np.column_stack([np.cos(ang) / max(rx, 1e-9), np.sin(ang) / max(ry, 1e-9)])
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
    # sides: vertex pairs (bottom, top) per angle, duplicated seam vertex so the strip closes
    ring_c = np.vstack([ring, ring[:1]])
    nrm_c = np.vstack([nrm, nrm[:1]])
    bottom = np.column_stack([ring_c, np.full(len(ring_c), z0)])
    top = np.column_stack([ring_c, np.full(len(ring_c), z1)])
    pos = np.vstack([bottom, top])
    nn = np.column_stack([np.vstack([nrm_c, nrm_c]), np.zeros(2 * len(ring_c))])
    m = len(ring_c)
    i = np.arange(segments)
    tris = np.concatenate([np.stack([i, i + 1, m + i + 1], axis=1), np.stack([i, m + i + 1, m + i], axis=1)])
    md.add(pos, nn, tris)
    # caps (fan)
    fan = np.stack([np.zeros(segments - 2, dtype=int), np.arange(1, segments - 1), np.arange(2, segments)], axis=1)
    md.add(np.column_stack([ring, np.full(segments, z1)]), np.tile([0.0, 0.0, 1.0], (segments, 1)), fan)
    md.add(np.column_stack([ring, np.full(segments, z0)]), np.tile([0.0, 0.0, -1.0], (segments, 1)), fan[:, ::-1])


# --------------------------------------------------------------------------------------------------------------
# GLB writer
# --------------------------------------------------------------------------------------------------------------


def _clean(value: Any) -> Any:
    """JSON-safe extras: drop ``None`` values, convert tuples and non-finite floats."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else None
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)


class _GlbWriter:
    def __init__(self) -> None:
        self.bin = bytearray()
        self.buffer_views: list[dict[str, Any]] = []
        self.accessors: list[dict[str, Any]] = []
        self.meshes: list[dict[str, Any]] = []
        self.materials: list[dict[str, Any]] = []
        self.nodes: list[dict[str, Any]] = []
        self._materials: dict[tuple, int] = {}

    # -- resources ----------------------------------------------------------------------------------------------
    def material(self, name: str, rgb: RGB, *, alpha: float = 1.0, metallic: float = 0.0, roughness: float = 0.85,
                 double_sided: bool = False) -> int:
        key = (tuple(round(c, 4) for c in rgb), round(alpha, 3), round(metallic, 3), round(roughness, 3),
               double_sided)
        if key in self._materials:
            return self._materials[key]
        mat: dict[str, Any] = {
            "name": name,
            "pbrMetallicRoughness": {
                "baseColorFactor": [round(rgb[0], 4), round(rgb[1], 4), round(rgb[2], 4), round(alpha, 3)],
                "metallicFactor": metallic,
                "roughnessFactor": roughness,
            },
        }
        if alpha < 1.0:
            mat["alphaMode"] = "BLEND"
        if double_sided:
            mat["doubleSided"] = True
        self.materials.append(mat)
        self._materials[key] = len(self.materials) - 1
        return self._materials[key]

    def _view(self, data: bytes, target: int) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        offset = len(self.bin)
        self.bin.extend(data)
        while len(self.bin) % 4:
            self.bin.append(0)
        self.buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        return len(self.buffer_views) - 1

    def _accessor(self, view: int, component: int, count: int, kind: str, *, lo: list[float] | None = None,
                  hi: list[float] | None = None) -> int:
        acc: dict[str, Any] = {"bufferView": view, "byteOffset": 0, "componentType": component, "count": count,
                               "type": kind}
        if lo is not None and hi is not None:
            acc["min"] = lo
            acc["max"] = hi
        self.accessors.append(acc)
        return len(self.accessors) - 1

    def mesh(self, name: str, prims: Iterable[tuple[_MeshData, int | Callable[[], int]]]) -> int | None:
        """Add a mesh; materials may be given lazily (a callable) so unused materials are never written."""
        primitives = []
        for md, mat in prims:
            if md.empty:
                continue
            if callable(mat):
                mat = mat()
            pos, nrm, idx = md.gltf_arrays()
            n = len(pos)
            pos_acc = self._accessor(self._view(pos.tobytes(), ARRAY_BUFFER), FLOAT, n, "VEC3",
                                     lo=[float(v) for v in pos.min(axis=0)], hi=[float(v) for v in pos.max(axis=0)])
            nrm_acc = self._accessor(self._view(nrm.tobytes(), ARRAY_BUFFER), FLOAT, n, "VEC3")
            if n < 65535:
                idx_bytes, comp = idx.astype(np.uint16).tobytes(), UNSIGNED_SHORT
            else:
                idx_bytes, comp = idx.astype(np.uint32).tobytes(), UNSIGNED_INT
            idx_acc = self._accessor(self._view(idx_bytes, ELEMENT_ARRAY_BUFFER), comp, len(idx), "SCALAR")
            primitives.append({"attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc}, "indices": idx_acc,
                               "material": mat, "mode": TRIANGLES})
        if not primitives:
            return None
        self.meshes.append({"name": name, "primitives": primitives})
        return len(self.meshes) - 1

    def node(self, name: str, *, mesh: int | None = None, translation: Sequence[float] | None = None,
             rotation: Sequence[float] | None = None, extras: dict[str, Any] | None = None,
             parent: int | None = None) -> int:
        node: dict[str, Any] = {"name": name}
        if mesh is not None:
            node["mesh"] = mesh
        if translation is not None and any(abs(v) > 1e-12 for v in translation):
            node["translation"] = [float(v) for v in translation]
        if rotation is not None and abs(rotation[3] - 1.0) > 1e-12:
            node["rotation"] = [float(v) for v in rotation]
        if extras:
            node["extras"] = _clean(extras)
        self.nodes.append(node)
        idx = len(self.nodes) - 1
        if parent is not None:
            self.nodes[parent].setdefault("children", []).append(idx)
        return idx

    def to_glb(self, *, scene_name: str, roots: list[int], asset_extras: dict[str, Any]) -> bytes:
        doc: dict[str, Any] = {
            "asset": {"version": "2.0", "generator": "Spatial Digital Twin exporter", "extras": _clean(asset_extras)},
            "scene": 0,
            "scenes": [{"name": scene_name, "nodes": roots}],
            "nodes": self.nodes,
        }
        if self.meshes:
            doc["meshes"] = self.meshes
            doc["accessors"] = self.accessors
            doc["bufferViews"] = self.buffer_views
            doc["buffers"] = [{"byteLength": len(self.bin)}]
        if self.materials:
            doc["materials"] = self.materials
        json_bytes = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        json_bytes += b" " * (-len(json_bytes) % 4)
        chunks = struct.pack("<II", len(json_bytes), CHUNK_JSON) + json_bytes
        if self.meshes:
            bin_bytes = bytes(self.bin) + b"\x00" * (-len(self.bin) % 4)
            chunks += struct.pack("<II", len(bin_bytes), CHUNK_BIN) + bin_bytes
        header = struct.pack("<III", GLB_MAGIC, 2, 12 + len(chunks))
        return header + chunks


def _yaw(theta: float) -> list[float]:
    """Quaternion (x, y, z, w) for a plan rotation (CCW about +z) = rotation about glTF +y."""
    return [0.0, math.sin(theta / 2.0), 0.0, math.cos(theta / 2.0)]


def _gl(x: float, y: float, z: float) -> list[float]:
    return [x, z, -y]


# --------------------------------------------------------------------------------------------------------------
# element builders
# --------------------------------------------------------------------------------------------------------------


def _band_side_filter(s0: float, s1: float, prev: Sequence[tuple[float, float]] | None,
                      nxt: Sequence[tuple[float, float]] | None, span: tuple[float, float]) -> SideFilter:
    """Faces shared with the neighbouring band are only emitted where that band is open (no hidden faces)."""

    def visible(p: np.ndarray, q: np.ndarray) -> list[tuple[float, float]]:
        if prev is not None and abs(p[0] - s0) < 1e-7 and abs(q[0] - s0) < 1e-7:
            return subtract_intervals([span], prev)
        if nxt is not None and abs(p[0] - s1) < 1e-7 and abs(q[0] - s1) < 1e-7:
            return subtract_intervals([span], nxt)
        return [span]

    return visible


def _wall_meshes(outline: WallOutline, openings: Sequence[Any]) -> tuple[_MeshData, _MeshData]:
    """Solid wall pieces (wall-local frame placed in the plan) and window glass panes."""
    solid, glass = _MeshData(), _MeshData()
    f = outline.frame
    rot = (f.ux, f.uy)
    origin = (f.ax, f.ay)
    bands = wall_bands(outline, openings)
    for k, band in enumerate(bands):
        prev = bands[k - 1].solids if k > 0 else None
        nxt = bands[k + 1].solids if k + 1 < len(bands) else None
        s0, s1 = band.s0, band.s1
        for z0, z1 in band.solids:
            _prism(solid, band.polygon, z0, z1, rot=rot, origin=origin,
                   side_filter=_band_side_filter(s0, s1, prev, nxt, (z0, z1)))
        for op in band.openings:
            if op.kind != "window":
                continue
            z0, z1 = opening_void(op, outline.wall.height)
            pane_t = min(PANE_THICKNESS, outline.wall.thickness * 0.5)
            _prism(glass, box(s0, -pane_t / 2, s1, pane_t / 2), z0, z1, rot=rot, origin=origin)
    return solid, glass


def _stair_mesh(st: Stair) -> _MeshData:
    md = _MeshData()
    poly = as_polygonal(polygon_from_coords(st.polygon))
    if poly.is_empty:
        return md
    d = np.array([math.cos(st.direction), math.sin(st.direction)])
    pts = np.asarray([c for p in _polygons(poly) for c in p.exterior.coords])
    proj = pts @ d
    t0, t1 = float(proj.min()), float(proj.max())
    n = max(1, st.steps)
    run = (t1 - t0) / n
    if run <= 1e-6:
        _prism(md, poly if isinstance(poly, Polygon) else poly.geoms[0], 0.0, st.rise)
        return md
    span = float(np.ptp(pts @ np.array([-d[1], d[0]]))) + 10.0
    centre = pts.mean(axis=0)
    for k in range(n):
        a, b = t0 + k * run, t0 + (k + 1) * run
        mid = centre + d * ((a + b) / 2 - float(centre @ d))
        strip = affinity.rotate(box(-(b - a) / 2, -span, (b - a) / 2, span), st.direction, origin=(0, 0),
                                use_radians=True)
        strip = affinity.translate(strip, mid[0], mid[1])
        for piece in _polygons(poly.intersection(strip)):
            _prism(md, piece, 0.0, st.rise * (k + 1) / n)
    return md


def _object_mesh(o: LayoutObject) -> _MeshData:
    md = _MeshData()
    w, d, h = o.size
    if o.shape == "round":
        _cylinder(md, w / 2, d / 2, 0.0, h)
    else:
        _prism(md, box(-w / 2, -d / 2, w / 2, d / 2), 0.0, h)
    return md


def _column_mesh(c: Column) -> _MeshData:
    md = _MeshData()
    w, d = c.size
    if c.shape == "round":
        _cylinder(md, w / 2, d / 2, 0.0, c.height)
    else:
        _prism(md, box(-w / 2, -d / 2, w / 2, d / 2), 0.0, c.height)
    return md


def _zone_mesh(z: Zone, z_base: float) -> _MeshData:
    md = _MeshData()
    for piece in _polygons(polygon_from_coords(z.polygon)):
        _prism(md, piece, z_base, z_base + ZONE_THICKNESS, bottom=False)
    return md


def _object_extras(o: LayoutObject) -> dict[str, Any]:
    return {
        "id": o.id, "type": "object", "category": o.category, "library_id": o.library_id, "label": o.label,
        "name": object_type_name(o), "size": list(o.size), "shape": o.shape, "seats": o.seats or None,
        "elevation": o.elevation or None, "rotation": o.rotation or None, "level": o.level,
        "group_id": o.group_id, "source": o.source, "locked": o.locked or None,
    }


# --------------------------------------------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------------------------------------------


def export_glb(layout: Layout, *, include_zones: bool = True, include_ceiling: bool = False,
               title: str | None = None) -> bytes:
    """Export a layout as a binary glTF 2.0 (GLB) file.

    Args:
        layout: The layout to export (all levels; each level is a child node offset by its elevation).
        include_zones: Add translucent slabs for zones.
        include_ceiling: Add a ceiling slab per room (or per floor outline) at the room / level height.
        title: Scene name; defaults to ``layout.metadata["name"]``.

    Returns:
        GLB bytes (little-endian, 4-byte aligned chunks).
    """
    name = title or layout_name(layout, "Layout")
    g = _GlbWriter()
    mats = layout.materials
    wall_rgb = parse_color(mats.walls, "#f2f0eb")

    def lazy(mat_name: str, rgb: RGB, **kw: Any) -> Callable[[], int]:
        return lambda: g.material(mat_name, rgb, **kw)

    m_floor = lazy("Floor", parse_color(mats.floor, "#d9d4cc"), roughness=0.9)
    m_wall = lazy("Walls", wall_rgb, roughness=0.9)
    m_partition = lazy("Partitions", mix(wall_rgb, (0.0, 0.0, 0.0), 0.04), roughness=0.9)
    m_glass = lazy("Glass", parse_color(GLASS_COLOR), alpha=GLASS_ALPHA, roughness=0.05, double_sided=True)
    m_rail = lazy("Railing", parse_color(RAILING_COLOR), metallic=0.6, roughness=0.4)
    m_column = lazy("Columns", mix(wall_rgb, parse_color(COLUMN_COLOR), 0.35), roughness=0.85)
    m_stair = lazy("Stairs", parse_color(STAIR_COLOR), roughness=0.8)
    m_ceiling = lazy("Ceiling", parse_color(mats.ceiling, "#ffffff"), roughness=0.95)

    root = g.node(name, extras={"type": "layout", "space_type": layout.space_type, "units": "m"})
    object_meshes: dict[tuple, int | None] = {}
    column_meshes: dict[tuple, int | None] = {}
    level_ids = levels_with_content(layout)

    for level_id in level_ids:
        lv = layout.level(level_id)
        lay = layout.for_level(level_id) if len(layout.levels) > 1 else layout
        level_node = g.node(f"Level {lv.name}", translation=[0.0, lv.elevation, 0.0], parent=root,
                            extras={"id": lv.id, "type": "level", "elevation": lv.elevation, "height": lv.height})
        geo = plan_geometry(layout, level_id)
        outlines = resolve_outlines(lay.walls)
        wall_union = unary_union([o.polygon() for o in outlines.values()]) if outlines else Polygon()

        # floor slab (rooms / derived outline, extended under the walls so door thresholds are closed)
        floor_md = _MeshData()
        floor_shape = as_polygonal(unary_union([geo.floor, wall_union])) if not wall_union.is_empty else geo.floor
        for piece in _polygons(floor_shape):
            _prism(floor_md, piece, -FLOOR_THICKNESS, 0.0)
        mesh = g.mesh("Floor", [(floor_md, m_floor)])
        if mesh is not None:
            g.node("Floor", mesh=mesh, parent=level_node,
                   extras={"type": "floor", "level": lv.id, "area_m2": round(float(geo.floor.area), 3),
                           "outline_known": geo.floor_known})

        # walls
        if lay.walls:
            walls_group = g.node("Walls", parent=level_node, extras={"type": "group"})
            by_wall: dict[str, list[Any]] = {}
            for op in lay.openings:
                by_wall.setdefault(op.wall_id, []).append(op)
            for w in lay.walls:
                outline = outlines[w.id]
                ops = by_wall.get(w.id, [])
                solid, glass = _wall_meshes(outline, ops)
                mat = {"glass": m_glass, "railing": m_rail, "partition": m_partition}.get(w.kind, m_wall)
                label = f"{w.kind.capitalize()} {w.id}"
                mesh = g.mesh(label, [(solid, mat), (glass, m_glass)])
                g.node(label, mesh=mesh, parent=walls_group, extras={
                    "id": w.id, "type": "wall", "kind": w.kind, "thickness": w.thickness, "height": w.height,
                    "length": round(w.length, 4), "a": list(w.a), "b": list(w.b), "source": w.source,
                    "openings": [{"id": op.id, "kind": op.kind, "offset": op.offset, "width": op.width,
                                  "height": op.height, "sill": op.sill, "swing": op.swing,
                                  "is_exit": op.is_exit or None, "is_entrance": op.is_entrance or None}
                                 for op in ops] or None,
                })

        # columns
        if lay.columns:
            cols_group = g.node("Columns", parent=level_node, extras={"type": "group"})
            for c in lay.columns:
                key = (c.shape, round(c.size[0], 4), round(c.size[1], 4), round(c.height, 4))
                if key not in column_meshes:
                    column_meshes[key] = g.mesh(f"Column {c.size[0]:.2f}x{c.size[1]:.2f}",
                                                [(_column_mesh(c), m_column)])
                g.node(f"Column {c.id}", mesh=column_meshes[key], parent=cols_group,
                       translation=_gl(c.center[0], c.center[1], 0.0), rotation=_yaw(c.rotation),
                       extras={"id": c.id, "type": "column", "shape": c.shape, "size": list(c.size),
                               "height": c.height})

        # stairs
        if lay.stairs:
            st_group = g.node("Stairs", parent=level_node, extras={"type": "group"})
            for st in lay.stairs:
                mesh = g.mesh(f"Stair {st.id}", [(_stair_mesh(st), m_stair)])
                g.node(f"Stair {st.id}", mesh=mesh, parent=st_group,
                       extras={"id": st.id, "type": "stair", "steps": st.steps, "rise": st.rise,
                               "direction": st.direction, "to_level": st.to_level})

        # objects
        if lay.objects:
            obj_group = g.node("Objects", parent=level_node, extras={"type": "group"})
            for o in sorted(lay.objects, key=lambda x: (x.category, x.id)):
                rgb = object_color(o)
                rough = 0.6 if o.category == "floor_finish" else 0.7
                mat = g.material(f"Object {o.category}", rgb, roughness=rough)  # used right away
                key = (o.shape, round(o.size[0], 4), round(o.size[1], 4), round(o.size[2], 4), mat)
                if key not in object_meshes:
                    object_meshes[key] = g.mesh(object_type_name(o), [(_object_mesh(o), mat)])
                g.node(object_display_name(o), mesh=object_meshes[key], parent=obj_group,
                       translation=_gl(o.position[0], o.position[1], o.elevation), rotation=_yaw(o.rotation),
                       extras=_object_extras(o))

        # zones
        if include_zones and lay.zones:
            zone_group = g.node("Zones", parent=level_node, extras={"type": "group"})
            for k, z in enumerate(lay.zones):
                rgb = zone_color(z)
                mat = g.material(f"Zone {z.kind}", rgb, alpha=ZONE_ALPHA, roughness=1.0, double_sided=True)
                mesh = g.mesh(f"Zone {z.name}", [(_zone_mesh(z, ZONE_BASE_Z + 0.002 * (k % 8)), mat)])
                if mesh is None:
                    continue
                g.node(f"Zone {z.name}", mesh=mesh, parent=zone_group,
                       extras={"id": z.id, "type": "zone", "kind": z.kind, "name": z.name, "color": z.color,
                               "area_m2": round(float(as_polygonal(polygon_from_coords(z.polygon)).area), 3)})

        # ceiling
        if include_ceiling:
            ceil_md = _MeshData()
            default_h = level_height(layout, level_id)
            if lay.rooms:
                for r in lay.rooms:
                    h = r.ceiling_height or default_h
                    for piece in _polygons(polygon_from_coords(r.polygon)):
                        _prism(ceil_md, piece, h, h + CEILING_THICKNESS)
            else:
                for piece in _polygons(geo.floor):
                    _prism(ceil_md, piece, default_h, default_h + CEILING_THICKNESS)
            mesh = g.mesh("Ceiling", [(ceil_md, m_ceiling)])
            if mesh is not None:
                g.node("Ceiling", mesh=mesh, parent=level_node, extras={"type": "ceiling", "level": lv.id})

        # key points (empty nodes, handy as named markers in DCC tools)
        if lay.key_points:
            kp_group = g.node("Key points", parent=level_node, extras={"type": "group"})
            for kp in lay.key_points:
                g.node(f"Key point {kp.name}", parent=kp_group, translation=_gl(kp.position[0], kp.position[1], 0.0),
                       extras={"id": kp.id, "type": "key_point", "kind": kp.kind, "name": kp.name})

    return g.to_glb(scene_name=name, roots=[root], asset_extras={
        "title": name, "units": "m", "space_type": layout.space_type, "schema_version": layout.schema_version,
        "up_axis": "Y", "coordinate_mapping": "glTF (x, y, z) = plan (x, z, -y)",
        "levels": [lv.id for lv in layout.levels],
    })
