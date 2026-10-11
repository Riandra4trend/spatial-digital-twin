"""DXF export of a layout for designers' CAD tools (DT-FR-70).

R2018 drawing in metres (``$INSUNITS = 6``, ``$MEASUREMENT = 1``) with AIA-style layers:

======================  =================================================================================
A-WALL                  walls and partitions: closed outlines of every solid wall piece (gaps at openings)
A-WALL-GLAZ             glass walls (same representation)
A-WALL-PATT             solid poche hatch of walls (switch off for outline-only plans)
A-FLOR-HRAL             railings
A-DOOR                  door leaves + swing arcs, sliding panels, dashed header lines over passages
A-GLAZ                  windows (three parallel lines across the wall)
A-COLS                  columns (outline + solid hatch)
A-FURN                  furniture outlines (table sets with chairs), one DXF group per object
A-AREA                  zones: translucent solid hatch + dashed outline
A-FLOR-STRS             stairs
A-ANNO-DIMS             dimensions (room extents, every wall)
A-ANNO-TEXT             labels: furniture, zones, key points (POINT + TEXT)
======================  =================================================================================

Element ids are attached as XDATA (application ``SDT``) so a DXF round trip can be traced to the twin.
"""
from __future__ import annotations

import io
import math
import re
from collections.abc import Sequence
from typing import Any

import ezdxf
from ezdxf.enums import TextEntityAlignment
from ezdxf.layouts import Modelspace
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from ..geometry.shapes import (
    as_polygonal, column_polygon, object_footprint, opening_interval, plan_geometry, polygon_from_coords,
)
from ..schemas.layout import Layout, LayoutObject, Opening
from ._common import layout_name, levels_with_content, object_display_name, zone_color
from ._walls import WallOutline, exterior_side, resolve_outlines, solid_pieces, swing_side, wall_bands
from .plan_draw import Shape, _free_label_point, _object_items

__all__ = ["DXF_LAYERS", "export_dxf"]

APP_ID = "SDT"
TEXT_STYLE = "SDT"
DIM_STYLE = "SDT_M"
TEXT_H = 0.15
SMALL_TEXT_H = 0.12

# name: (ACI colour, lineweight in 1/100 mm, linetype, description)
DXF_LAYERS: dict[str, tuple[int, int, str, str]] = {
    "A-WALL": (7, 50, "Continuous", "Walls and partitions"),
    "A-WALL-GLAZ": (4, 35, "Continuous", "Glass walls"),
    "A-WALL-PATT": (8, 0, "Continuous", "Wall poche hatch"),
    "A-FLOR-HRAL": (8, 25, "Continuous", "Railings"),
    "A-DOOR": (2, 25, "Continuous", "Doors and openings"),
    "A-GLAZ": (5, 25, "Continuous", "Windows"),
    "A-COLS": (8, 50, "Continuous", "Columns"),
    "A-FURN": (30, 18, "Continuous", "Furniture and equipment"),
    "A-AREA": (9, 13, "Continuous", "Zones"),
    "A-FLOR-STRS": (8, 25, "Continuous", "Stairs"),
    "A-ANNO-DIMS": (3, 18, "Continuous", "Dimensions"),
    "A-ANNO-TEXT": (7, 18, "Continuous", "Labels"),
}


def _xdata(entity: Any, **values: Any) -> None:
    tags = [(1000, f"{k}={v}") for k, v in values.items() if v is not None and v != ""]
    if tags:
        entity.set_xdata(APP_ID, tags)


def _rgb(c: tuple[float, float, float]) -> tuple[int, int, int]:
    return (int(round(c[0] * 255)), int(round(c[1] * 255)), int(round(c[2] * 255)))


def _ring(poly: Polygon) -> list[list[tuple[float, float]]]:
    return [list(poly.exterior.coords)[:-1]] + [list(r.coords)[:-1] for r in poly.interiors]


def _polys(g: Any) -> list[Polygon]:
    g = as_polygonal(g)
    if g.is_empty:
        return []
    return [g] if isinstance(g, Polygon) else [p for p in g.geoms if not p.is_empty]


def _group_name(oid: str) -> str:
    return "SDT_" + re.sub(r"[^A-Za-z0-9_\-]", "_", oid)[:200]


class _Writer:
    def __init__(self, layout: Layout) -> None:
        self.layout = layout
        self.doc = ezdxf.new("R2018", setup=["linetypes"], units=6)
        self.msp: Modelspace = self.doc.modelspace()
        self.back: list[str] = []  # handles drawn first (zone hatches, wall poche)
        self.extent: list[float] | None = None  # model extents (min x, min y, max x, max y)
        self._group_names: set[str] = set()
        self._setup()

    # -- document resources -------------------------------------------------------------------------------------
    def _setup(self) -> None:
        doc = self.doc
        hdr = doc.header
        hdr["$INSUNITS"] = 6
        hdr["$MEASUREMENT"] = 1
        hdr["$LUNITS"] = 2
        hdr["$LUPREC"] = 3
        hdr["$AUNITS"] = 0
        hdr["$AUPREC"] = 2
        hdr["$LTSCALE"] = 1.0
        hdr["$PDMODE"] = 35
        hdr["$PDSIZE"] = 0.15
        hdr["$LWDISPLAY"] = 1
        if APP_ID not in doc.appids:
            doc.appids.add(APP_ID)
        if TEXT_STYLE not in doc.styles:
            doc.styles.add(TEXT_STYLE, font="arial.ttf")
        for name, (color, lw, ltype, desc) in DXF_LAYERS.items():
            layer = doc.layers.add(name, color=color, linetype=ltype)
            if lw:
                layer.dxf.lineweight = lw
            layer.description = desc
        ds = doc.dimstyles.add(DIM_STYLE)
        for key, value in {
            "dimtxt": TEXT_H, "dimasz": 0.12, "dimtsz": 0.08, "dimexe": 0.08, "dimexo": 0.06, "dimgap": 0.04,
            "dimdec": 2, "dimlunit": 2, "dimtad": 1, "dimtih": 0, "dimtoh": 0, "dimzin": 0, "dimdsep": ord("."),
            "dimlfac": 1.0, "dimscale": 1.0, "dimclrd": 3, "dimclre": 3, "dimclrt": 7,
        }.items():
            ds.set_dxf_attrib(key, value)
        try:
            ds.dxf.dimtxsty = TEXT_STYLE
        except Exception:  # noqa: BLE001 - older ezdxf: keep the default text style
            pass
        hdr["$DIMSTYLE"] = DIM_STYLE
        hdr["$TEXTSTYLE"] = TEXT_STYLE
        name = layout_name(self.layout, "Layout")
        cv = hdr.custom_vars
        cv.append("Title", name[:250])
        cv.append("Generator", "Spatial Digital Twin")
        cv.append("Units", "metres")
        cv.append("Accuracy", "Not survey-grade: dimensions +/-2% with a reference distance, +/-5% automatic")

    # -- primitives ---------------------------------------------------------------------------------------------
    def polyline(self, pts: Sequence[tuple[float, float]], layer: str, *, closed: bool = True,
                 linetype: str | None = None, ltscale: float | None = None) -> Any:
        attribs: dict[str, Any] = {"layer": layer}
        if linetype:
            attribs["linetype"] = linetype
        if ltscale:
            attribs["ltscale"] = ltscale
        return self.msp.add_lwpolyline([(float(x), float(y)) for x, y in pts], close=closed, dxfattribs=attribs)

    def line(self, a: tuple[float, float], b: tuple[float, float], layer: str, **attribs: Any) -> Any:
        return self.msp.add_line(a, b, dxfattribs={"layer": layer, **attribs})

    def text(self, value: str, pos: tuple[float, float], layer: str = "A-ANNO-TEXT", height: float = TEXT_H,
             align: TextEntityAlignment = TextEntityAlignment.MIDDLE_CENTER, rotation: float = 0.0) -> Any:
        t = self.msp.add_text(value, height=height, rotation=rotation,
                              dxfattribs={"layer": layer, "style": TEXT_STYLE})
        t.set_placement(pos, align=align)
        return t

    def hatch(self, poly: Polygon, layer: str, *, rgb: tuple[int, int, int] | None = None,
              transparency: float | None = None, color: int | None = None) -> Any:
        h = self.msp.add_hatch(color=color if color is not None else 256, dxfattribs={"layer": layer})
        rings = _ring(poly)
        h.paths.add_polyline_path(rings[0], is_closed=True, flags=1)  # external
        for hole in rings[1:]:
            h.paths.add_polyline_path(hole, is_closed=True, flags=0)  # inner boundary (hole)
        if rgb is not None:
            h.rgb = rgb
        if transparency is not None:
            h.transparency = transparency
        return h

    # -- elements -----------------------------------------------------------------------------------------------
    def walls(self, lay: Layout, outlines: dict[str, WallOutline], floor: Any,
              by_wall: dict[str, list[Opening]]) -> None:
        poche: list[Polygon] = []
        for w in lay.walls:
            o = outlines[w.id]
            layer = {"glass": "A-WALL-GLAZ", "railing": "A-FLOR-HRAL"}.get(w.kind, "A-WALL")
            pieces = solid_pieces(o, wall_bands(o, by_wall.get(w.id, [])))
            for piece in pieces:
                pl = self.polyline(list(piece.exterior.coords)[:-1], layer)
                _xdata(pl, id=w.id, type="wall", kind=w.kind, thickness=f"{w.thickness:.4f}",
                       height=f"{w.height:.3f}")
                if w.kind in ("wall", "partition"):
                    poche.append(piece)
            for op in by_wall.get(w.id, []):
                self.opening(op, o, floor)
        if poche:
            for piece in _polys(unary_union(poche)):
                h = self.hatch(piece, "A-WALL-PATT", color=8)
                self.back.append(h.dxf.handle)

    def opening(self, op: Opening, o: WallOutline, floor: Any) -> None:
        f = o.frame
        h = o.half
        s0, s1 = opening_interval(op, o.wall)
        width = s1 - s0
        mid = (s0 + s1) / 2
        created: list[Any] = []
        if op.kind == "window":
            for n in (-h, 0.0, h):
                created.append(self.line(f.at(s0, n), f.at(s1, n), "A-GLAZ"))
        elif op.kind == "door" and op.swing in ("in", "out", "double"):
            side = swing_side(f, mid, h, floor, "out" if op.swing == "out" else "in")
            n_face = side * h
            leaves = [(s0, width, 1.0)] if op.swing != "double" else [(s0, width / 2, 1.0), (s1, width / 2, -1.0)]
            for hinge_s, leaf, direction in leaves:
                hinge = f.at(hinge_s, n_face)
                open_end = f.at(hinge_s, n_face + side * leaf)
                closed = f.at(hinge_s + direction * leaf, n_face)
                created.append(self.line(hinge, open_end, "A-DOOR"))
                a0 = math.degrees(math.atan2(open_end[1] - hinge[1], open_end[0] - hinge[0]))
                a1 = math.degrees(math.atan2(closed[1] - hinge[1], closed[0] - hinge[0]))
                sweep = (a1 - a0 + 180.0) % 360.0 - 180.0
                start, end = (a0, a1) if sweep > 0 else (a1, a0)  # DXF arcs run counter-clockwise
                created.append(self.msp.add_arc(hinge, leaf, start, end, dxfattribs={"layer": "A-DOOR"}))
        elif op.kind == "door" and op.swing == "sliding":
            panel = min(0.04, h)
            overlap = width * 0.55
            for a, b, n0 in ((s0, s0 + overlap, -panel), (s1 - overlap, s1, 0.0)):
                created.append(self.polyline([f.at(a, n0), f.at(b, n0), f.at(b, n0 + panel), f.at(a, n0 + panel)],
                                             "A-DOOR"))
        else:  # passage (or a door without leaf): header lines above the opening, dashed
            for n in (-h, h):
                created.append(self.line(f.at(s0, n), f.at(s1, n), "A-DOOR", linetype="DASHED", ltscale=0.25))
        for e in created:
            _xdata(e, id=op.id, type="opening", kind=op.kind, wall=op.wall_id, width=f"{op.width:.4f}",
                   swing=op.swing, exit=int(op.is_exit), entrance=int(op.is_entrance))

    def columns(self, lay: Layout) -> None:
        for c in lay.columns:
            w, d = c.size
            if c.shape == "round" and abs(w - d) < 1e-6:
                e = self.msp.add_circle(c.center, w / 2, dxfattribs={"layer": "A-COLS"})
            elif c.shape == "round":
                major = (w / 2 * math.cos(c.rotation), w / 2 * math.sin(c.rotation)) if w >= d else \
                    (-d / 2 * math.sin(c.rotation), d / 2 * math.cos(c.rotation))
                e = self.msp.add_ellipse(c.center, major_axis=(*major, 0.0), ratio=min(w, d) / max(w, d),
                                         dxfattribs={"layer": "A-COLS"})
            else:
                e = self.polyline(list(column_polygon(c).exterior.coords)[:-1], "A-COLS")
            _xdata(e, id=c.id, type="column", shape=c.shape)
            self.hatch(column_polygon(c), "A-COLS", color=8)

    def objects(self, lay: Layout, footprints: dict[str, Polygon]) -> None:
        for o in lay.objects:
            entities = self.object_entities(o, footprints.get(o.id))
            if entities:
                self.group(o.id, object_display_name(o), entities)

    def group(self, element_id: str, description: str, entities: list[Any]) -> None:
        """One named DXF group per object so a designer can select / move the whole set at once."""
        name = base = _group_name(element_id)
        k = 1
        while name.upper() in self._group_names:  # group names are case-insensitive
            k += 1
            name = f"{base}_{k}"
        self._group_names.add(name.upper())
        groups = self.doc.groups
        attribs = {"description": description[:200], "unnamed": 0, "selectable": 1}
        try:
            # GroupCollection.new() checks the name with a linear scan (quadratic for thousands of objects);
            # names are unique by construction here, so use the collection's own constructor directly.
            group = groups._new(name, attribs) if hasattr(groups, "_new") else groups.new(name, description[:200])
            group.extend(entities)
        except Exception:  # noqa: BLE001 - grouping is a convenience and never blocks the export
            pass

    def object_entities(self, o: LayoutObject, footprint: Polygon | None = None) -> list[Any]:
        out: list[Any] = []
        w, d, _ = o.size
        shapes = [it for it in _object_items(o, (1, 1, 1, 1), (0, 0, 0, 1), 0.5, None) if isinstance(it, Shape)]
        simple = len(shapes) <= 1
        if simple and o.shape == "round":
            if abs(w - d) < 1e-6:
                main = self.msp.add_circle(o.position, w / 2, dxfattribs={"layer": "A-FURN"})
            else:
                rot = o.rotation + (0.0 if w >= d else math.pi / 2)
                r = max(w, d) / 2
                main = self.msp.add_ellipse(o.position, major_axis=(r * math.cos(rot), r * math.sin(rot), 0.0),
                                            ratio=min(w, d) / max(w, d), dxfattribs={"layer": "A-FURN"})
            out.append(main)
        elif simple:
            fp = footprint if footprint is not None else object_footprint(o)
            main = self.polyline(list(fp.exterior.coords)[:-1], "A-FURN")
            out.append(main)
        else:
            main = None
            for sh in shapes:
                ring = sh.rings[0]
                pl = self.polyline(ring, "A-FURN")
                out.append(pl)
                main = pl  # the table top is emitted last
        if main is not None:
            _xdata(main, id=o.id, type="object", category=o.category, library_id=o.library_id, label=o.label,
                   size=f"{w:.3f}x{d:.3f}x{o.size[2]:.3f}", rotation=f"{o.rotation:.5f}", seats=o.seats or None)
        label = (o.label or "").strip() or object_display_name(o)
        if label:
            h = max(0.06, min(SMALL_TEXT_H, min(w, d) * 0.18))
            out.append(self.text(label, o.position, height=h))
        return out

    def zones(self, lay: Layout, obstacles: list[Polygon]) -> None:
        for z in lay.zones:
            poly = as_polygonal(polygon_from_coords(z.polygon))
            if poly.is_empty:
                continue
            rgb = _rgb(zone_color(z))
            for piece in _polys(poly):
                h = self.hatch(piece, "A-AREA", rgb=rgb, transparency=0.75)
                _xdata(h, id=z.id, type="zone", kind=z.kind, name=z.name)
                self.back.append(h.dxf.handle)
                pl = self.polyline(list(piece.exterior.coords)[:-1], "A-AREA", linetype="DASHED", ltscale=0.4)
                pl.rgb = rgb
            self.text(z.name, _free_label_point(poly, obstacles), height=TEXT_H * 1.2)

    def stairs(self, lay: Layout) -> None:
        for st in lay.stairs:
            poly = as_polygonal(polygon_from_coords(st.polygon))
            for piece in _polys(poly):
                pl = self.polyline(list(piece.exterior.coords)[:-1], "A-FLOR-STRS")
                _xdata(pl, id=st.id, type="stair", steps=st.steps, rise=f"{st.rise:.3f}")
            if poly.is_empty:
                continue
            dvec = (math.cos(st.direction), math.sin(st.direction))
            coords = [c for p in _polys(poly) for c in p.exterior.coords]
            proj = [x * dvec[0] + y * dvec[1] for x, y in coords]
            t0, t1 = min(proj), max(proj)
            cen = poly.centroid
            cp = cen.x * dvec[0] + cen.y * dvec[1]
            span = max(poly.bounds[2] - poly.bounds[0], poly.bounds[3] - poly.bounds[1]) + 1.0
            for k in range(1, max(st.steps, 1)):
                t = t0 + (t1 - t0) * k / st.steps
                px, py = cen.x + dvec[0] * (t - cp), cen.y + dvec[1] * (t - cp)
                cut = LineString([(px + dvec[1] * span, py - dvec[0] * span), (px - dvec[1] * span, py + dvec[0] * span)])
                seg = poly.intersection(cut)
                for part in getattr(seg, "geoms", [seg]):
                    if part.geom_type == "LineString" and not part.is_empty:
                        cs = list(part.coords)
                        self.line(cs[0], cs[-1], "A-FLOR-STRS")
            a = (cen.x + dvec[0] * (t0 - cp + (t1 - t0) * 0.1), cen.y + dvec[1] * (t0 - cp + (t1 - t0) * 0.1))
            b = (cen.x + dvec[0] * (t1 - cp - (t1 - t0) * 0.1), cen.y + dvec[1] * (t1 - cp - (t1 - t0) * 0.1))
            self.line(a, b, "A-FLOR-STRS")
            for sgn in (1, -1):
                ang = st.direction + math.pi + sgn * math.radians(25)
                self.line(b, (b[0] + 0.25 * math.cos(ang), b[1] + 0.25 * math.sin(ang)), "A-FLOR-STRS")
            self.text("UP", a, height=SMALL_TEXT_H)

    def key_points(self, lay: Layout) -> None:
        for kp in lay.key_points:
            p = self.msp.add_point(kp.position, dxfattribs={"layer": "A-ANNO-TEXT"})
            _xdata(p, id=kp.id, type="key_point", kind=kp.kind, name=kp.name)
            self.text(kp.name, (kp.position[0] + 0.15, kp.position[1]), height=SMALL_TEXT_H,
                      align=TextEntityAlignment.MIDDLE_LEFT)

    def dimensions(self, lay: Layout, outlines: dict[str, WallOutline], floor: Any, building: Any) -> None:
        attribs = {"layer": "A-ANNO-DIMS"}
        for w in lay.walls:
            o = outlines[w.id]
            side = exterior_side(o, building) or 1
            dim = self.msp.add_aligned_dim(p1=w.a, p2=w.b, distance=side * (o.half + 0.5), dimstyle=DIM_STYLE,
                                           dxfattribs=attribs)
            dim.render()
        rooms = [as_polygonal(polygon_from_coords(r.polygon)) for r in lay.rooms] or [as_polygonal(floor)]
        bx0, by0, bx1, by1 = building.bounds if not building.is_empty else (0.0, 0.0, 0.0, 0.0)
        for poly in rooms:
            if poly.is_empty:
                continue
            x0, y0, x1, y1 = poly.bounds
            if x1 - x0 > 0.05:
                dim = self.msp.add_linear_dim(base=(x0, by0 - 1.4), p1=(x0, y0), p2=(x1, y0), angle=0,
                                              dimstyle=DIM_STYLE, dxfattribs=attribs)
                dim.render()
            if y1 - y0 > 0.05:
                dim = self.msp.add_linear_dim(base=(bx0 - 1.4, y0), p1=(x0, y0), p2=(x0, y1), angle=90,
                                              dimstyle=DIM_STYLE, dxfattribs=attribs)
                dim.render()

    # -- driver -------------------------------------------------------------------------------------------------
    def run(self) -> bytes:
        layout = self.layout
        for level_id in levels_with_content(layout):
            lay = layout.for_level(level_id) if len(layout.levels) > 1 else layout
            geo = plan_geometry(layout, level_id)
            outlines = resolve_outlines(lay.walls)
            by_wall: dict[str, list[Opening]] = {}
            for op in lay.openings:
                by_wall.setdefault(op.wall_id, []).append(op)
            wall_union = unary_union([o.polygon() for o in outlines.values()]) if outlines else Polygon()
            building = as_polygonal(unary_union([geo.floor, wall_union])) if not wall_union.is_empty else geo.floor
            footprints = geo.footprints
            self.zones(lay, [footprints[o.id] for o in lay.objects if o.id in footprints])
            self.walls(lay, outlines, geo.floor, by_wall)
            self.columns(lay)
            self.stairs(lay)
            self.objects(lay, footprints)
            self.key_points(lay)
            self.dimensions(lay, outlines, geo.floor, building)
            for g in [building, *footprints.values()] + [as_polygonal(polygon_from_coords(z.polygon))
                                                          for z in lay.zones]:
                if g is not None and not g.is_empty:
                    self._grow(g.bounds)
            for kp in lay.key_points:
                self._grow((*kp.position, *kp.position))
        if self.back:
            self.msp.set_redraw_order({h: f"{i + 1:X}" for i, h in enumerate(self.back)})
        self._zoom_extents()
        stream = io.StringIO()
        self.doc.write(stream)
        return self.doc.encode(stream.getvalue())

    def _grow(self, b: Sequence[float]) -> None:
        if self.extent is None:
            self.extent = [b[0], b[1], b[2], b[3]]
        else:
            self.extent = [min(self.extent[0], b[0]), min(self.extent[1], b[1]), max(self.extent[2], b[2]),
                           max(self.extent[3], b[3])]

    def _zoom_extents(self) -> None:
        """Header extents and the initial view (computed from the layout: dimension strings sit within 2 m)."""
        if self.extent is None:
            return
        x0, y0, x1, y1 = self.extent
        x0, y0, x1, y1 = x0 - 2.0, y0 - 2.0, x1 + 1.2, y1 + 1.2
        # Drawing.write() copies the model space layout extents into $EXTMIN / $EXTMAX
        self.msp.dxf.extmin = (x0, y0, 0.0)
        self.msp.dxf.extmax = (x1, y1, 0.0)
        self.doc.header["$EXTMIN"] = (x0, y0, 0.0)
        self.doc.header["$EXTMAX"] = (x1, y1, 0.0)
        self.doc.set_modelspace_vport(height=max(y1 - y0, (x1 - x0) * 0.6, 1.0) * 1.05,
                                      center=((x0 + x1) / 2, (y0 + y1) / 2))


def export_dxf(layout: Layout) -> bytes:
    """Export a layout as an AutoCAD R2018 DXF (text, UTF-8) in metres; see the module docstring for layers."""
    return _Writer(layout).run()
