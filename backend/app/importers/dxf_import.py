"""Classical (deterministic) DXF floor-plan import (DT-FR-07).

Pipeline:

1. read the file with ezdxf's recover mode (damaged files, binary DXF, legacy code pages); DWG is refused;
2. resolve drawing units (``$INSUNITS``, or a guess from the drawing extents for unitless files, or
   ``unit_override``) and convert everything to metres;
3. walk model space, exploding block references (``virtual_entities``, nested blocks included; entities on
   layer ``0`` inherit the reference's layer); lines, polylines (bulges flattened), arcs, circles, ellipses and
   splines are collected with the role guessed from their layer name (English and Indonesian keywords);
4. wall faces: collinear pieces are merged, parallel face pairs 0.05–0.5 m apart become centre-line walls with
   that thickness, remaining single lines become 0.15 m walls;
5. openings: gaps between collinear walls that contain a door arc, window lines or passage header lines are
   bridged (one wall with an opening); door arcs / door blocks / window lines drawn over continuous walls are
   attached to the nearest wall;
6. corners and T-junctions are closed, collinear touching pieces merged, rooms found by polygonising the
   centre lines (named after the largest text inside), exterior doors flagged as exits.

The result is meant to be reviewed by a person (and aligned to the scan with a similarity transform) before it
replaces anything in a layout.
"""
from __future__ import annotations

import fnmatch
import io
import math
import re
import struct
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import shapely
from pydantic import BaseModel, Field
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.ops import unary_union

from ..geometry.shapes import wall_polygon
from ..schemas.layout import Column, Opening, Room, Wall
from ._segments import (
    Gap, Seg, WallLine, collinear_gaps, join_corners, merge_collinear, merge_intervals, merge_wall_lines,
    pair_parallel, snap_tees,
)

__all__ = ["DxfImportResult", "LayerInfo", "import_dxf"]

MAX_ENTITIES = 200_000
MAX_BLOCK_DEPTH = 8
DEFAULT_THICKNESS = 0.15
MIN_PAIR_D, MAX_PAIR_D = 0.05, 0.5
MIN_WALL_LEN = 0.05
MIN_SINGLE_LEN = 0.3
MIN_GAP, MAX_GAP = 0.25, 6.0
CHORD_TOL = 0.01  # metres, polyline bulges / arcs / splines

# metres per drawing unit for $INSUNITS codes
INSUNITS_M: dict[int, float] = {
    1: 0.0254, 2: 0.3048, 3: 1609.344, 4: 0.001, 5: 0.01, 6: 1.0, 7: 1000.0, 8: 2.54e-8, 9: 2.54e-5,
    10: 0.9144, 11: 1e-10, 12: 1e-9, 13: 1e-6, 14: 0.1, 15: 10.0, 16: 100.0, 21: 1200.0 / 3937.0,
    22: 100.0 / 3937.0, 23: 3600.0 / 3937.0, 24: 6336000.0 / 3937.0,
}
UNIT_NAMES: dict[int, str] = {
    0: "unitless", 1: "in", 2: "ft", 3: "mi", 4: "mm", 5: "cm", 6: "m", 7: "km", 8: "µin", 9: "mil", 10: "yd",
    11: "Å", 12: "nm", 13: "µm", 14: "dm", 15: "dam", 16: "hm", 21: "US survey ft", 22: "US survey in",
    23: "US survey yd", 24: "US survey mi",
}
UNIT_ALIASES: dict[str, float] = {
    "m": 1.0, "meter": 1.0, "metre": 1.0, "meters": 1.0, "metres": 1.0, "mm": 0.001, "millimeter": 0.001,
    "millimetre": 0.001, "cm": 0.01, "centimeter": 0.01, "centimetre": 0.01, "dm": 0.1, "in": 0.0254,
    "inch": 0.0254, "inches": 0.0254, "ft": 0.3048, "foot": 0.3048, "feet": 0.3048, "yd": 0.9144,
    "yard": 0.9144, "km": 1000.0,
}

# --------------------------------------------------------------------------------------------------------------
# result models
# --------------------------------------------------------------------------------------------------------------


class LayerInfo(BaseModel):
    name: str
    entities: int
    guessed_role: str


class DxfImportResult(BaseModel):
    """Walls, openings and rooms in metres (DXF coordinates, before alignment to the scan)."""

    walls: list[Wall] = Field(default_factory=list)
    openings: list[Opening] = Field(default_factory=list)
    rooms: list[Room] = Field(default_factory=list)
    columns: list[Column] = Field(default_factory=list)
    layers: list[LayerInfo] = Field(default_factory=list)
    units: str = "m"
    scale_to_m: float = 1.0
    bounds: tuple[float, float, float, float] | None = None
    warnings: list[str] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)


# --------------------------------------------------------------------------------------------------------------
# layer roles
# --------------------------------------------------------------------------------------------------------------

_ANNOTATION = ("DIM", "ANNO", "TEXT", "TEKS", "NOTE", "NOTASI", "CATATAN", "TITLE", "JUDUL", "GRID", "AXIS",
               "SUMBU", "HATCH", "PATT", "ARSIR", "DEFPOINTS", "VPORT", "VIEWPORT", "LEGEND", "KETERANGAN",
               "SYMB", "IDEN", "TAG", "LABEL", "FRAME", "BORDER", "KOP")
_WALL = ("WALL", "DINDING", "TEMBOK", "PARTITION", "PARTISI", "SEKAT", "MAUER", "WAND", "MURO", "MUR")
_RAIL = ("HRAL", "RAILING", "RELING", "PAGAR", "BALUSTRADE", "HANDRAIL")
_GLASS = ("GLAZ", "GLASS", "KACA", "CURTAIN", "CRTN")
_DOOR = ("DOOR", "PINTU", "TUER", "PUERTA", "PORTE")
_WINDOW = ("WINDOW", "JENDELA", "GLAZ", "GLASS", "KACA", "FENSTER", "VENTANA", "BOUVENLIGHT", "BOVENLICHT")
_COLUMN = ("COLUMN", "KOLOM", "PILLAR", "PILAR", "COLS", "STRUCT-COL", "TIANG")
_FURN = ("FURN", "MEBEL", "PERABOT", "FURNITURE", "FFE", "EQPM", "EQUIP", "MEJA", "KURSI", "INTERIOR")
_STAIR = ("STAIR", "STRS", "TANGGA", "RAMP")
_SHORT_TOKENS = {"COL": "column", "DR": "door", "WIN": "window", "WD": "window", "W": "", "D": ""}

ROLES = ("wall", "door", "window", "column", "furniture", "stair", "annotation", "other")


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^A-Z0-9]+", name.upper()) if t]


def _has(name: str, words: Iterable[str]) -> bool:
    up = name.upper()
    return any(w in up for w in words)


def guess_layer_role(name: str) -> tuple[str, str]:
    """(role, wall kind) for a layer name; the wall kind is ``glass`` / ``railing`` / ``wall``."""
    up = name.upper()
    if _has(up, _ANNOTATION):
        return "annotation", ""
    if _has(up, _RAIL):
        return "wall", "railing"
    if _has(up, _WALL):
        return "wall", "glass" if _has(up, _GLASS) else "wall"
    if _has(up, _DOOR):
        return "door", ""
    if _has(up, _WINDOW):
        return "window", ""
    if _has(up, _COLUMN):
        return "column", ""
    if _has(up, _FURN):
        return "furniture", ""
    if _has(up, _STAIR):
        return "stair", ""
    for tok in _tokens(up):
        role = _SHORT_TOKENS.get(tok)
        if role:
            return role, ""
    return "other", ""


def _matches(name: str, patterns: Sequence[str] | None) -> bool:
    if not patterns:
        return False
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, p.lower()) for p in patterns)


# --------------------------------------------------------------------------------------------------------------
# entity collection
# --------------------------------------------------------------------------------------------------------------


@dataclass
class _Arc:
    center: np.ndarray
    radius: float
    p_start: np.ndarray
    p_end: np.ndarray
    p_mid: np.ndarray
    sweep: float          # degrees, positive
    layer: str
    block: str | None
    insert_id: int


@dataclass
class _Line:
    a: np.ndarray
    b: np.ndarray
    layer: str
    block: str | None
    insert_id: int
    dashed: bool
    door_arc: bool = False     # piece of a door-like arc (never wall line work)


@dataclass
class _Text:
    pos: np.ndarray
    text: str
    height: float
    layer: str


@dataclass
class _Collected:
    lines: list[_Line] = field(default_factory=list)
    arcs: list[_Arc] = field(default_factory=list)
    circles: list[tuple[np.ndarray, float, str]] = field(default_factory=list)
    closed: list[tuple[np.ndarray, str]] = field(default_factory=list)   # closed polylines (columns)
    texts: list[_Text] = field(default_factory=list)
    inserts: dict[int, tuple[str, str, list[np.ndarray]]] = field(default_factory=dict)  # id -> (name, layer, pts)
    layer_counts: Counter = field(default_factory=Counter)
    entity_count: int = 0
    truncated: bool = False
    skipped: Counter = field(default_factory=Counter)


_SKIP_TYPES = {"DIMENSION", "ARC_DIMENSION", "LEADER", "MLEADER", "MULTILEADER", "VIEWPORT", "IMAGE", "WIPEOUT",
               "3DSOLID", "BODY", "REGION", "MESH", "ACAD_TABLE", "TOLERANCE", "RAY", "XLINE", "OLE2FRAME",
               "ATTDEF", "UNDERLAY", "PDFUNDERLAY", "DWFUNDERLAY", "DGNUNDERLAY", "HELIX", "SURFACE", "3DFACE",
               "SOLID", "TRACE", "SHAPE", "POINT", "HATCH", "MPOLYGON", "LIGHT", "SUN"}


def _layer_linetype(doc: Any, layer: str) -> str:
    try:
        return str(doc.layers.get(layer).dxf.linetype)
    except Exception:  # noqa: BLE001
        return "CONTINUOUS"


def _is_dashed(linetype: str) -> bool:
    lt = linetype.upper()
    return any(k in lt for k in ("DASH", "HIDDEN", "DOT", "CENTER", "PHANTOM", "DIVIDE", "BORDER", "PUTUS"))


def _walk(doc: Any, entities: Iterable[Any], scale: float, out: _Collected, *, inherit_layer: str | None = None,
          block: str | None = None, insert_id: int = -1, depth: int = 0, insert_linetype: str = "") -> None:
    from ezdxf import path as dxfpath

    flat = CHORD_TOL / scale
    for e in entities:
        if out.entity_count >= MAX_ENTITIES:
            out.truncated = True
            return
        try:
            kind = e.dxftype()
            layer = str(e.dxf.get("layer", "0") or "0")
        except Exception:  # noqa: BLE001 - malformed entity: skip it
            continue
        if layer == "0" and inherit_layer:
            layer = inherit_layer
        out.entity_count += 1
        out.layer_counts[layer] += 1
        if kind == "INSERT":
            if depth >= MAX_BLOCK_DEPTH:
                out.skipped["nested block depth"] += 1
                continue
            name = str(e.dxf.get("name", ""))
            iid = len(out.inserts) if depth == 0 else insert_id
            if depth == 0:
                out.inserts[iid] = (name, layer, [])
            try:
                children = list(e.virtual_entities())
            except Exception:  # noqa: BLE001 - broken block definitions are skipped
                out.skipped["unexplodable block"] += 1
                continue
            lt = str(e.dxf.get("linetype", "BYLAYER"))
            _walk(doc, children, scale, out, inherit_layer=layer, block=block or name, insert_id=iid,
                  depth=depth + 1, insert_linetype=lt)
            continue
        if kind in _SKIP_TYPES:
            out.skipped[kind] += 1
            continue
        if kind in ("TEXT", "MTEXT", "ATTRIB"):
            try:
                if kind == "MTEXT":
                    txt, pos, h = e.plain_text(), e.dxf.insert, e.dxf.get("char_height", 1.0)
                else:
                    txt = e.dxf.get("text", "")
                    pos = e.dxf.align_point if (e.dxf.get("halign", 0) or e.dxf.get("valign", 0)) and \
                        e.dxf.hasattr("align_point") else e.dxf.insert
                    h = e.dxf.get("height", 1.0)
                pos = e.ocs().to_wcs(pos) if kind != "MTEXT" else pos
                out.texts.append(_Text(np.array([pos[0] * scale, pos[1] * scale]), str(txt).strip(),
                                       float(h) * scale, layer))
            except Exception:  # noqa: BLE001
                out.skipped["unreadable text"] += 1
            continue
        lt = str(e.dxf.get("linetype", "BYLAYER")).upper()
        if lt == "BYLAYER":
            lt = _layer_linetype(doc, layer)
        elif lt == "BYBLOCK":
            lt = insert_linetype.upper() if insert_linetype and insert_linetype.upper() != "BYLAYER" else \
                _layer_linetype(doc, layer)
        dashed = _is_dashed(lt)
        try:
            if kind == "LINE":
                a, b = e.dxf.start, e.dxf.end
                _add_line(out, np.array([a[0], a[1]]) * scale, np.array([b[0], b[1]]) * scale, layer, block,
                          insert_id, dashed)
                continue
            if kind == "CIRCLE":
                c = e.ocs().to_wcs(e.dxf.center)
                out.circles.append((np.array([c[0], c[1]]) * scale, float(e.dxf.radius) * scale, layer))
                _track_insert(out, insert_id, [np.array([c[0], c[1]]) * scale])
                continue
            if kind == "ARC":
                pth = dxfpath.make_path(e)
                pts = np.array([(v.x, v.y) for v in pth.flattening(flat)]) * scale
                c = e.ocs().to_wcs(e.dxf.center)
                sweep = (float(e.dxf.end_angle) - float(e.dxf.start_angle)) % 360.0 or 360.0
                arc = _Arc(np.array([c[0], c[1]]) * scale, float(e.dxf.radius) * scale, pts[0], pts[-1],
                           pts[len(pts) // 2], sweep, layer, block, insert_id)
                out.arcs.append(arc)
                _add_polyline(out, pts, layer, block, insert_id, dashed, closed=False, door_arc=_arc_is_doorlike(arc))
                continue
            if kind in ("POLYLINE",) and (e.is_poly_face_mesh or e.is_polygon_mesh):
                out.skipped["mesh polyline"] += 1
                continue
            if kind in ("LWPOLYLINE", "POLYLINE", "ELLIPSE", "SPLINE"):
                pth = dxfpath.make_path(e)
                for sub in pth.sub_paths():
                    pts = np.array([(v.x, v.y) for v in sub.flattening(flat)]) * scale
                    if len(pts) < 2:
                        continue
                    closed = bool(np.allclose(pts[0], pts[-1], atol=1e-9)) or \
                        (kind in ("LWPOLYLINE", "POLYLINE") and bool(getattr(e, "is_closed", False)))
                    if closed and len(pts) >= 3:
                        out.closed.append((pts if not np.allclose(pts[0], pts[-1]) else pts[:-1], layer))
                    _add_polyline(out, pts, layer, block, insert_id, dashed, closed=closed)
                continue
            out.skipped[kind] += 1
        except Exception:  # noqa: BLE001 - one bad entity never aborts the import
            out.skipped[f"unreadable {kind}"] += 1


def _track_insert(out: _Collected, insert_id: int, pts: list[np.ndarray]) -> None:
    if insert_id >= 0 and insert_id in out.inserts:
        out.inserts[insert_id][2].extend(pts)


def _add_line(out: _Collected, a: np.ndarray, b: np.ndarray, layer: str, block: str | None, insert_id: int,
              dashed: bool, door_arc: bool = False) -> None:
    if float(np.hypot(*(b - a))) < 1e-6:
        return
    out.lines.append(_Line(a, b, layer, block, insert_id, dashed, door_arc))
    _track_insert(out, insert_id, [a, b])


def _add_polyline(out: _Collected, pts: np.ndarray, layer: str, block: str | None, insert_id: int, dashed: bool,
                  closed: bool, door_arc: bool = False) -> None:
    for k in range(len(pts) - 1):
        _add_line(out, pts[k], pts[k + 1], layer, block, insert_id, dashed, door_arc)
    if closed and len(pts) >= 3 and not np.allclose(pts[0], pts[-1]):
        _add_line(out, pts[-1], pts[0], layer, block, insert_id, dashed, door_arc)


# --------------------------------------------------------------------------------------------------------------
# reading and units
# --------------------------------------------------------------------------------------------------------------


def _read(data: bytes) -> Any:
    from ezdxf import recover
    from ezdxf.lldxf.const import DXFError

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ValueError("DXF data must be bytes")
    data = bytes(data)
    if len(data.strip()) == 0:
        raise ValueError("the DXF file is empty")
    head = data[:32]
    if head[:4] == b"AC10" or (head[:2] == b"AC" and head[2:6].isdigit()):
        raise ValueError("DWG files are not supported: save the drawing as DXF (R2000 or newer) and upload again")
    if head.startswith(b"%PDF"):
        raise ValueError("this is a PDF, not a DXF: use the PDF floor-plan import instead")
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"BM")):
        raise ValueError("this is an image, not a DXF: use the image floor-plan import instead")
    if b"\x00" in data[:2048] and not data.startswith(b"AutoCAD Binary DXF"):
        raise ValueError("not a DXF file (binary content)")
    try:
        if data.startswith(b"AutoCAD Binary DXF"):
            from ezdxf.document import Drawing
            from ezdxf.lldxf.tagger import binary_tags_loader

            doc = Drawing.load(binary_tags_loader(data, errors="surrogateescape"))
            doc.audit()
        else:
            doc, _auditor = recover.read(io.BytesIO(data))
    except DXFError as exc:
        raise ValueError(f"not a valid DXF file: {exc}") from exc
    except (UnicodeDecodeError, EOFError, IndexError, KeyError, TypeError, ValueError, struct.error) as exc:
        raise ValueError(f"not a valid DXF file: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - surface any parser failure as a clear input error
        raise ValueError(f"could not read the DXF file: {exc}") from exc
    return doc


def _unit_scale(doc: Any, unit_override: str | float | None, warnings: list[str]) -> tuple[float, str]:
    if unit_override is not None:
        if isinstance(unit_override, (int, float)) and not isinstance(unit_override, bool):
            if not math.isfinite(float(unit_override)) or float(unit_override) <= 0:
                raise ValueError("unit_override must be a positive number of metres per drawing unit")
            return float(unit_override), f"{float(unit_override):g} m"
        key = str(unit_override).strip().lower()
        if key not in UNIT_ALIASES:
            raise ValueError(f"unknown unit '{unit_override}' (use m, cm, mm, in, ft or a metres-per-unit number)")
        return UNIT_ALIASES[key], key
    try:
        code = int(doc.header.get("$INSUNITS", 0) or 0)
    except (TypeError, ValueError):
        code = 0
    if code in INSUNITS_M:
        return INSUNITS_M[code], UNIT_NAMES.get(code, str(code))
    if code != 0:
        warnings.append(f"unsupported $INSUNITS={code}; drawing units guessed from the extents")
    # unitless: guess from the extents of the drawing
    from ezdxf import bbox

    try:
        ext = bbox.extents(doc.modelspace(), fast=True)
        size = max(ext.size.x, ext.size.y) if ext.has_data else 0.0
    except Exception:  # noqa: BLE001
        size = 0.0
    imperial = int(doc.header.get("$MEASUREMENT", 1) or 0) == 0 and "$MEASUREMENT" in doc.header
    if imperial:
        scale, name = (0.0254, "in") if size > 400 else (0.3048, "ft")
    elif size > 2000:
        scale, name = 0.001, "mm"
    elif size > 300:
        scale, name = 0.01, "cm"
    else:
        scale, name = 1.0, "m"
    warnings.append(f"drawing units are not set ($INSUNITS=0); assumed {name} from the drawing extents - pass "
                    f"unit_override if the plan comes out at the wrong size")
    return scale, name


# --------------------------------------------------------------------------------------------------------------
# openings
# --------------------------------------------------------------------------------------------------------------


@dataclass
class _OpeningRec:
    center: np.ndarray
    direction: np.ndarray     # along the wall
    width: float
    kind: str                 # door / window / opening
    swing: str = "in"
    open_side_point: np.ndarray | None = None   # a point on the side the leaf opens to
    conf: float = 0.8


def _gap_region(g: Gap, t: float) -> Polygon:
    u = (g.q - g.p) / max(g.width, 1e-9)
    n = np.array([-u[1], u[0]])
    h = t / 2 + 0.15
    p0, p1 = g.p - u * 0.02, g.q + u * 0.02
    return Polygon([tuple(p0 - n * h), tuple(p1 - n * h), tuple(p1 + n * h), tuple(p0 + n * h)])


def _arc_is_doorlike(arc: _Arc) -> bool:
    return 0.3 <= arc.radius <= 2.5 and 45.0 <= arc.sweep <= 135.0


# --------------------------------------------------------------------------------------------------------------
# main entry point
# --------------------------------------------------------------------------------------------------------------


def import_dxf(data: bytes, *, wall_layers: Sequence[str] | None = None, door_layers: Sequence[str] | None = None,
               window_layers: Sequence[str] | None = None, unit_override: str | float | None = None) -> DxfImportResult:
    """Extract walls, openings and rooms from a DXF floor plan.

    Args:
        data: DXF file content (ASCII or binary DXF).
        wall_layers / door_layers / window_layers: layer names or glob patterns (case-insensitive) that override
            the role guessed from layer names.
        unit_override: drawing unit (``"mm"``, ``"cm"``, ``"m"``, ``"in"``, ``"ft"``) or metres per unit.

    Raises:
        ValueError: the bytes are not a readable DXF (DWG, PDF, images and garbage are refused with a clear message).
    """
    warnings: list[str] = []
    doc = _read(data)
    scale, unit_name = _unit_scale(doc, unit_override, warnings)

    col = _Collected()
    _walk(doc, doc.modelspace(), scale, col)
    if col.truncated:
        warnings.append(f"the drawing has more than {MAX_ENTITIES:,} entities; only the first {MAX_ENTITIES:,} "
                        f"were read")

    # roles per layer
    roles: dict[str, tuple[str, str]] = {}
    for name in col.layer_counts:
        role, kind = guess_layer_role(name)
        if wall_layers is not None:
            role = "wall" if _matches(name, wall_layers) else ("other" if role == "wall" else role)
            if role == "wall":
                kind = kind or ("glass" if _has(name, _GLASS) else "wall")
        if door_layers is not None:
            role = "door" if _matches(name, door_layers) else ("other" if role == "door" else role)
        if window_layers is not None:
            role = "window" if _matches(name, window_layers) else ("other" if role == "window" else role)
        roles[name] = (role, kind or "wall")
    has_walls = any(r == "wall" for r, _ in roles.values())
    if not has_walls and col.lines:
        warnings.append("no wall layer recognised (expected names such as WALL / DINDING / TEMBOK); line work on "
                        "unclassified layers was used as walls - pass wall_layers to choose explicitly")

    def role_of(layer: str) -> str:
        r = roles.get(layer, ("other", "wall"))[0]
        if not has_walls and r == "other":
            return "wall"
        return r

    def kind_of(layer: str) -> str:
        return roles.get(layer, ("other", "wall"))[1] or "wall"

    def is_door_block(name: str | None, layer: str) -> bool:
        return (bool(name) and _has(name or "", _DOOR)) or role_of(layer) == "door"

    # bounds of everything we read
    pts = [p for ln in col.lines for p in (ln.a, ln.b)] + [c for c, _, _ in col.circles]
    bounds: tuple[float, float, float, float] | None = None
    if pts:
        arr = np.array(pts)
        bounds = (float(arr[:, 0].min()), float(arr[:, 1].min()), float(arr[:, 0].max()), float(arr[:, 1].max()))
        extent = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
        if extent > 5000:
            warnings.append(f"the drawing spans {extent:,.0f} m - check the drawing units")
        elif extent < 1.0:
            warnings.append(f"the drawing spans only {extent:.2f} m - check the drawing units")
        if max(abs(v) for v in bounds) > 90_000:
            warnings.append("coordinates are very far from the origin; they were kept as drawn")

    # ---- walls ------------------------------------------------------------------------------------------------
    wall_segs = [Seg(float(l.a[0]), float(l.a[1]), float(l.b[0]), float(l.b[1]), tag=kind_of(l.layer))
                 for l in col.lines if role_of(l.layer) == "wall" and not l.door_arc
                 and not (l.block and is_door_block(l.block, l.layer))]
    faces = merge_collinear(wall_segs, angle_tol=math.radians(0.5), dist_tol=0.005, gap_tol=0.005)
    paired, leftovers = pair_parallel(faces, min_d=MIN_PAIR_D, max_d=MAX_PAIR_D, angle_tol=math.radians(2.0),
                                      min_overlap=0.05, min_leftover=0.01,
                                      compatible=lambda a, b: a.tag == b.tag)
    lines: list[WallLine] = []
    for w in paired:
        i, j = w.meta["faces"]
        w.kind = faces[i].tag or "wall"
        lines.append(w)
    lines = merge_wall_lines(lines, angle_tol=math.radians(1.0), dist_tol=0.02, gap_tol=0.02, thick_tol=0.03)

    # ---- door / window / passage symbols ------------------------------------------------------------------------
    door_arcs = [a for a in col.arcs
                 if _arc_is_doorlike(a) and role_of(a.layer) not in ("annotation", "furniture", "stair", "column")]
    door_lines = [l for l in col.lines if role_of(l.layer) == "door" or (l.block and is_door_block(l.block, l.layer))]
    window_lines = [l for l in col.lines if role_of(l.layer) == "window"]
    arc_used = [False] * len(door_arcs)
    win_used = [False] * len(window_lines)
    openings: list[_OpeningRec] = []

    # bridge gaps that hold a symbol
    def bridge_pass(lines: list[WallLine]) -> list[WallLine]:
        gaps = collinear_gaps(lines, min_gap=MIN_GAP, max_gap=MAX_GAP, angle_tol=math.radians(1.0), dist_tol=0.03,
                              thick_tol=0.03)
        if not gaps:
            return lines
        from shapely.strtree import STRtree

        arc_tree_pts = [Point(*a.center) for a in door_arcs]
        arc_tree = STRtree(arc_tree_pts + [Point(*a.p_start) for a in door_arcs]) if door_arcs else None
        win_geoms = [LineString([tuple(l.a), tuple(l.b)]) for l in window_lines]
        win_tree = STRtree(win_geoms) if win_geoms else None
        door_geoms = [LineString([tuple(l.a), tuple(l.b)]) for l in door_lines]
        door_tree = STRtree(door_geoms) if door_geoms else None
        merged_into: dict[int, int] = {}

        def root(k: int) -> int:
            while k in merged_into:
                k = merged_into[k]
            return k

        spans: dict[int, list[np.ndarray]] = {k: [l.a, l.b] for k, l in enumerate(lines)}
        for g in sorted(gaps, key=lambda g: g.width):
            t = max(lines[g.i].t, lines[g.j].t)
            region = _gap_region(g, t)
            grown = region.buffer(0.05)
            n_arcs = len(door_arcs)
            arc_cand = sorted({int(k) % n_arcs for k in arc_tree.query(grown)}) if arc_tree is not None else []
            arcs_in = [k for k in arc_cand
                       if grown.covers(arc_tree_pts[k]) or (grown.covers(Point(*door_arcs[k].p_start)) and
                                                            grown.covers(Point(*door_arcs[k].p_end)))]
            win_cand = [int(k) for k in win_tree.query(grown)] if win_tree is not None else []
            wins_in = [k for k in win_cand if _seg_in_region(window_lines[k], grown)]
            door_cand = [int(k) for k in door_tree.query(grown)] if door_tree is not None else []
            doors_in = [door_lines[k] for k in door_cand if _seg_in_region(door_lines[k], grown)]
            if not (arcs_in or wins_in or doors_in):
                continue
            u = (g.q - g.p) / max(g.width, 1e-9)
            rec = _OpeningRec(g.center, u, g.width, "opening", "none")
            if arcs_in:
                rec.kind = "door"
                rec.swing = "double" if len(arcs_in) >= 2 else "in"
                a = door_arcs[arcs_in[0]]
                rec.open_side_point = a.p_mid
                for k in arcs_in:
                    arc_used[k] = True
            elif wins_in and len(wins_in) >= len(doors_in):
                rec.kind = "window"
                for k in wins_in:
                    win_used[k] = True
            else:
                dashed = all(l.dashed for l in doors_in)
                rec.kind, rec.swing = ("opening", "none") if dashed else ("door", "sliding")
            openings.append(rec)
            ri, rj = root(g.i), root(g.j)
            if ri != rj:
                spans[ri] = spans[ri] + spans.pop(rj)
                merged_into[rj] = ri
        out: list[WallLine] = []
        for k, l in enumerate(lines):
            if k in merged_into:
                continue
            if k in spans and len(spans[k]) > 2:
                u = l.unit()
                proj = [float(p @ u) for p in spans[k]]
                lo, hi = int(np.argmin(proj)), int(np.argmax(proj))
                n = l.normal()
                off = float(l.a @ n)
                a = u * proj[lo] + n * off
                b = u * proj[hi] + n * off
                out.append(WallLine(a, b, l.t, l.kind, l.conf, l.single, dict(l.meta)))
            else:
                out.append(l)
        return out

    lines = bridge_pass(lines)

    # corners and T-junctions of double-line walls
    def reach(a: WallLine, b: WallLine) -> float:
        return b.t / 2 + 0.06

    joined = join_corners(lines, reach=reach, min_angle=math.radians(20), tol=0.02)
    snap_tees(lines, reach=reach, min_angle=math.radians(20), tol=0.02, skip=joined)

    # single-line walls: line work not explained by the double-line walls
    covered = unary_union([LineString([tuple(l.a), tuple(l.b)]).buffer(l.t / 2 + 0.02, cap_style="square")
                           for l in lines]) if lines else Polygon()
    pieces: list[tuple[np.ndarray, np.ndarray, str]] = []
    for s in merge_collinear(leftovers, angle_tol=math.radians(0.5), dist_tol=0.005, gap_tol=0.005):
        geom = s.line()
        rest = geom.difference(covered) if not covered.is_empty else geom
        for part in getattr(rest, "geoms", [rest]):
            if part.is_empty or part.geom_type != "LineString" or part.length < 0.01:
                continue
            c = list(part.coords)
            pieces.append((np.array(c[0]), np.array(c[-1]), s.tag or "wall"))
    singles = [WallLine(a, b, DEFAULT_THICKNESS, tag, 0.5, single=True) for a, b, tag in _long_chains(pieces)]
    if singles:
        singles = merge_wall_lines(singles, angle_tol=math.radians(1.0), dist_tol=0.01, gap_tol=0.01,
                                   thick_tol=0.01)
        n_double = len(lines)
        lines = lines + singles
        lines = bridge_pass(lines)
        joined = join_corners(lines, reach=reach, min_angle=math.radians(20), tol=0.02)
        snap_tees(lines, reach=reach, min_angle=math.radians(20), tol=0.02, skip=joined)
        if n_double == 0:
            warnings.append("walls are drawn as single lines; thickness set to 0.15 m")

    lines = merge_wall_lines(lines, angle_tol=math.radians(1.0), dist_tol=0.02, gap_tol=0.02, thick_tol=0.03)
    lines = [l for l in lines if l.length >= MIN_WALL_LEN]

    # symbols drawn over continuous walls
    index = _WallIndex(lines)
    for k, a in enumerate(door_arcs):
        if arc_used[k] or not lines:
            continue
        rec = _door_on_wall(a, index)
        if rec is not None:
            openings.append(rec)
            arc_used[k] = True
    _windows_on_walls(window_lines, win_used, index, openings)
    _door_blocks(col, index, openings, door_arcs, is_door_block)

    # ---- rooms, walls, openings -----------------------------------------------------------------------------
    walls: list[Wall] = []
    wall_lines: list[WallLine] = []
    for l in lines:
        kind = l.kind if l.kind in ("glass", "railing") else ("partition" if l.t < 0.125 and not l.single
                                                                else "wall")
        try:
            walls.append(Wall(a=(float(l.a[0]), float(l.a[1])), b=(float(l.b[0]), float(l.b[1])),
                              thickness=float(min(max(l.t, 0.02), 3.0)), kind=kind, source="imported",
                              confidence=round(float(l.conf), 2)))
            wall_lines.append(l)
        except ValueError:
            continue
    rooms, room_union = _rooms(walls, col.texts)
    result_openings = _assign_openings(openings, walls, room_union)

    columns = _columns(col, role_of)
    layer_infos = [LayerInfo(name=name, entities=int(count), guessed_role=roles.get(name, ("other", ""))[0])
                   for name, count in sorted(col.layer_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    if not walls:
        warnings.append("no walls were found in the drawing")
    stats = {
        "entities": col.entity_count, "lines": len(col.lines), "arcs": len(col.arcs), "wall_faces": len(faces),
        "double_line_walls": sum(1 for l in wall_lines if not l.single),
        "single_line_walls": sum(1 for l in wall_lines if l.single), "door_symbols": len(door_arcs),
        "window_symbols": len(window_lines), "blocks": len(col.inserts),
    }
    for kind, count in col.skipped.most_common(5):
        stats[f"skipped:{kind}"] = int(count)
    return DxfImportResult(walls=walls, openings=result_openings, rooms=rooms, columns=columns, layers=layer_infos,
                           units=unit_name, scale_to_m=scale, bounds=bounds, warnings=warnings, stats=stats)


# --------------------------------------------------------------------------------------------------------------
# helpers for symbols, rooms and columns
# --------------------------------------------------------------------------------------------------------------


def _long_chains(pieces: Sequence[tuple[np.ndarray, np.ndarray, str]], min_len: float = MIN_SINGLE_LEN,
                 snap: float = 0.005) -> list[tuple[np.ndarray, np.ndarray, str]]:
    """Keep leftover line work that forms connected chains of at least ``min_len``.

    Isolated short strokes (wall caps, jambs, hatch remnants) are dropped, while flattened arcs - many short
    chords joined end to end - survive as curved single-line walls.
    """
    if not pieces:
        return []
    ends = [Point(*p) for a, b, _ in pieces for p in (a, b)]
    parent = list(range(len(pieces)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    from shapely.strtree import STRtree

    tree = STRtree(ends)
    left, right = tree.query(ends, predicate="dwithin", distance=snap)
    for i, j in zip(left.tolist(), right.tolist()):
        ri, rj = find(i // 2), find(j // 2)
        if ri != rj:
            parent[ri] = rj
    total: dict[int, float] = {}
    for k, (a, b, _) in enumerate(pieces):
        total[find(k)] = total.get(find(k), 0.0) + float(np.hypot(*(b - a)))
    return [pc for k, pc in enumerate(pieces) if total[find(k)] >= min_len]


def _seg_in_region(l: _Line, region: Polygon) -> bool:
    mid = (l.a + l.b) / 2
    if not region.covers(Point(*mid)):
        return False
    geom = LineString([tuple(l.a), tuple(l.b)])
    inside = geom.intersection(region).length
    return inside >= 0.5 * geom.length


class _WallIndex:
    """Spatial index over centre lines (nearest-wall queries stay fast for large plans)."""

    def __init__(self, lines: Sequence[WallLine]) -> None:
        from shapely.strtree import STRtree

        self.lines = list(lines)
        self.geoms = [l.line() for l in self.lines]
        self.tree = STRtree(self.geoms) if self.geoms else None
        self.max_half = max((l.t for l in self.lines), default=0.0) / 2.0

    def near(self, p: np.ndarray, reach: float) -> list[int]:
        if self.tree is None:
            return []
        return [int(k) for k in self.tree.query(Point(*p), predicate="dwithin", distance=reach)]


def _nearest_wall(p: np.ndarray, direction: np.ndarray | None, index: "_WallIndex",
                  slack: float = 0.06) -> int | None:
    best: tuple[float, int] | None = None
    pt = Point(*p)
    lines, geoms = index.lines, index.geoms
    for k in index.near(p, index.max_half + slack):
        l, g = lines[k], geoms[k]
        d = g.distance(pt)
        if d > l.t / 2 + slack:
            continue
        if direction is not None:
            u = l.unit()
            if abs(float(u @ direction)) < math.cos(math.radians(12)):
                continue
        if best is None or d < best[0]:
            best = (d, k)
    return best[1] if best else None


def _door_on_wall(a: _Arc, index: _WallIndex) -> _OpeningRec | None:
    """A door arc over a continuous wall: one arc end lies on the wall (closed leaf), the hinge at a jamb."""
    for closed, opened in ((a.p_start, a.p_end), (a.p_end, a.p_start)):
        d = closed - a.center
        if float(np.hypot(*d)) < 1e-6:
            continue
        u = d / float(np.hypot(*d))
        k = _nearest_wall((a.center + closed) / 2, u, index)
        if k is None:
            continue
        return _OpeningRec((a.center + closed) / 2, u, a.radius, "door", "in", opened, conf=0.7)
    return None


def _windows_on_walls(window_lines: Sequence[_Line], used: list[bool], index: _WallIndex,
                      openings: list[_OpeningRec]) -> None:
    lines = index.lines
    if not lines:
        return
    per_wall: dict[int, list[tuple[float, float]]] = {}
    for k, wl in enumerate(window_lines):
        if used[k]:
            continue
        d = wl.b - wl.a
        length = float(np.hypot(*d))
        if length < 0.2:
            continue
        idx = _nearest_wall((wl.a + wl.b) / 2, d / length, index, slack=0.1)
        if idx is None:
            continue
        u = lines[idx].unit()
        ta, tb = float((wl.a - lines[idx].a) @ u), float((wl.b - lines[idx].a) @ u)
        per_wall.setdefault(idx, []).append((min(ta, tb), max(ta, tb)))
        used[k] = True
    for idx, spans in per_wall.items():
        l = lines[idx]
        u = l.unit()
        for lo, hi in merge_intervals(spans, gap=0.02):
            lo, hi = max(lo, 0.0), min(hi, l.length)
            if hi - lo < 0.3:
                continue
            openings.append(_OpeningRec(l.a + u * ((lo + hi) / 2), u, hi - lo, "window", "none", conf=0.6))


def _door_blocks(col: _Collected, index: _WallIndex, openings: list[_OpeningRec], door_arcs: Sequence[_Arc],
                 is_door_block: Callable[[str | None, str], bool]) -> None:
    """Door blocks without an arc: the block's extent along the nearest wall."""
    lines = index.lines
    if not lines:
        return
    with_arcs = {a.insert_id for a in door_arcs}
    for iid, (name, layer, pts) in col.inserts.items():
        if iid in with_arcs or not pts or not is_door_block(name, layer):
            continue
        arr = np.array(pts)
        c = arr.mean(axis=0)
        k = _nearest_wall(c, None, index, slack=0.6)
        if k is None:
            continue
        l = lines[k]
        u = l.unit()
        proj = (arr - l.a) @ u
        lo, hi = max(float(proj.min()), 0.0), min(float(proj.max()), l.length)
        if hi - lo < 0.4 or hi - lo > 3.0:
            continue
        if any(float(np.hypot(*(o.center - (l.a + u * ((lo + hi) / 2))))) < (hi - lo) / 2 for o in openings):
            continue
        openings.append(_OpeningRec(l.a + u * ((lo + hi) / 2), u, hi - lo, "door", "in", conf=0.5))


def _rooms(walls: Sequence[Wall], texts: Sequence[_Text]) -> tuple[list[Room], Any]:
    if len(walls) < 3:
        return [], Polygon()
    lines = MultiLineString([[w.a, w.b] for w in walls])
    try:
        noded = shapely.node(lines)
        faces = list(shapely.get_parts(shapely.polygonize(list(shapely.get_parts(noded)))))
    except Exception:  # noqa: BLE001 - topology failure: no rooms rather than no import
        return [], Polygon()
    solid = unary_union([wall_polygon(w) for w in walls])
    rooms: list[Room] = []
    interiors = []
    for face in sorted(faces, key=lambda f: -f.area):
        inner = face.difference(solid)
        parts = [p for p in getattr(inner, "geoms", [inner]) if isinstance(p, Polygon) and not p.is_empty]
        if not parts:
            continue
        poly = max(parts, key=lambda p: p.area).simplify(0.005)
        if poly.area < 1.0 or not isinstance(poly, Polygon):
            continue
        interiors.append(face)
        name = _room_name(poly, texts) or f"Room {len(rooms) + 1}"
        coords = [(round(x, 4), round(y, 4)) for x, y in list(poly.exterior.coords)[:-1]]
        try:
            rooms.append(Room(name=name, polygon=coords, source="imported", confidence=0.7))
        except ValueError:
            continue
    return rooms, unary_union(interiors) if interiors else Polygon()


def _room_name(poly: Polygon, texts: Sequence[_Text]) -> str | None:
    best: tuple[float, str] | None = None
    for t in texts:
        s = t.text.strip()
        if not s or len(s) > 60 or re.fullmatch(r"[\d\s.,:;+\-x×/%m²]*", s):
            continue
        if not poly.covers(Point(*t.pos)):
            continue
        if best is None or t.height > best[0]:
            best = (t.height, s.splitlines()[0][:60])
    return best[1] if best else None


def _assign_openings(recs: Sequence[_OpeningRec], walls: Sequence[Wall], rooms: Any) -> list[Opening]:
    out: list[Opening] = []
    if not walls:
        return out
    from shapely.strtree import STRtree

    geoms = [LineString([w.a, w.b]) for w in walls]
    tree = STRtree(geoms)
    max_half = max(w.thickness for w in walls) / 2
    taken: list[tuple[str, float, float]] = []
    for rec in recs:
        best: tuple[float, int] | None = None
        for k in tree.query(Point(*rec.center), predicate="dwithin", distance=max_half + 0.08):
            k = int(k)
            w = walls[k]
            d = geoms[k].distance(Point(*rec.center))
            if d > w.thickness / 2 + 0.08:
                continue
            u = np.array(w.b) - np.array(w.a)
            u = u / max(float(np.hypot(*u)), 1e-9)
            if abs(float(u @ rec.direction)) < math.cos(math.radians(12)):
                continue
            if best is None or d < best[0]:
                best = (d, k)
        if best is None:
            continue
        w = walls[best[1]]
        a = np.array(w.a)
        u = (np.array(w.b) - a) / w.length
        offset = float((rec.center - a) @ u)
        width = min(rec.width, w.length)
        offset = min(max(offset, width / 2), w.length - width / 2)
        if width <= 0.1 + 1e-9:
            continue
        if any(wid == w.id and abs(off - offset) < (width + wd) / 2 - 0.01 for wid, off, wd in taken):
            continue  # overlapping duplicate (e.g. a door block and its arc)
        taken.append((w.id, offset, width))
        swing = rec.swing
        n = np.array([-u[1], u[0]])
        centre = a + u * offset
        probe = w.thickness / 2 + 0.3
        left_in = not rooms.is_empty and rooms.covers(Point(*(centre + n * probe)))
        right_in = not rooms.is_empty and rooms.covers(Point(*(centre - n * probe)))
        exterior = (left_in != right_in) and not rooms.is_empty
        if rec.kind == "door" and swing in ("in", "out") and rec.open_side_point is not None:
            side = 1 if float((rec.open_side_point - centre) @ n) > 0 else -1
            side_in = left_in if side > 0 else right_in
            other_in = right_in if side > 0 else left_in
            swing = "out" if (exterior and not side_in and other_in) else "in"
        kind = rec.kind
        try:
            out.append(Opening(
                wall_id=w.id, kind=kind, offset=round(offset, 4), width=round(width, 4),
                height=1.2 if kind == "window" else 2.1, sill=0.9 if kind == "window" else 0.0,
                swing=swing if kind != "window" else "none", is_exit=bool(exterior and kind != "window"),
                source="imported", confidence=round(rec.conf, 2),
            ))
        except ValueError:
            continue
    return out


def _columns(col: _Collected, role_of: Callable[[str], str]) -> list[Column]:
    out: list[Column] = []
    for center, r, layer in col.circles:
        if role_of(layer) != "column" or not (0.05 <= r <= 1.0):
            continue
        out.append(Column(center=(float(center[0]), float(center[1])), size=(2 * r, 2 * r), shape="round",
                          source="imported", confidence=0.7))
    for pts, layer in col.closed:
        if role_of(layer) != "column" or len(pts) < 3:
            continue
        poly = Polygon(pts)
        if not poly.is_valid or poly.area < 0.005:
            continue
        rect = poly.minimum_rotated_rectangle
        c = list(rect.exterior.coords)
        e1 = np.array(c[1]) - np.array(c[0])
        e2 = np.array(c[2]) - np.array(c[1])
        w, d = float(np.hypot(*e1)), float(np.hypot(*e2))
        if max(w, d) > 2.0 or min(w, d) < 0.05:
            continue
        rot = math.atan2(e1[1], e1[0])
        cen = poly.centroid
        out.append(Column(center=(cen.x, cen.y), size=(w, d), shape="rect", rotation=rot, source="imported",
                          confidence=0.7))
    return out
