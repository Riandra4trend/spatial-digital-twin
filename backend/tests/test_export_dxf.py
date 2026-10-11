"""DXF export: document setup, layers, entities and a lossless geometric round trip through the importer."""
from __future__ import annotations

import io
import math
from collections import Counter

import ezdxf
import numpy as np
import pytest

from app.demo_layouts import DEMO_LAYOUTS, cafe_layout, office_layout
from app.exporters.dxf import DXF_LAYERS, export_dxf
from app.geometry.shapes import opening_interval, wall_frame
from app.importers.dxf_import import import_dxf
from app.schemas.layout import Column, KeyPoint, Layout, LayoutObject, Stair, Wall

SPEC_LAYERS = {"A-WALL", "A-WALL-GLAZ", "A-DOOR", "A-GLAZ", "A-COLS", "A-FURN", "A-AREA", "A-ANNO-DIMS",
               "A-ANNO-TEXT"}


def read(data: bytes) -> ezdxf.document.Drawing:
    return ezdxf.read(io.StringIO(data.decode("utf-8")))


def test_header_layers_and_audit() -> None:
    doc = read(export_dxf(cafe_layout()))
    assert doc.dxfversion == "AC1032"  # R2018
    assert doc.header["$INSUNITS"] == 6
    assert doc.header["$MEASUREMENT"] == 1
    names = {layer.dxf.name for layer in doc.layers}
    assert SPEC_LAYERS <= names and set(DXF_LAYERS) <= names
    assert "SDT_M" in doc.dimstyles
    assert doc.dimstyles.get("SDT_M").dxf.dimtxt == pytest.approx(0.15)
    auditor = doc.audit()
    assert not auditor.has_errors
    extmin, extmax = doc.header["$EXTMIN"], doc.header["$EXTMAX"]
    assert extmin[0] < 0 < 14 < extmax[0] and extmin[1] < 0 < 10 < extmax[1]


def test_entities_per_layer_for_the_cafe() -> None:
    layout = cafe_layout()
    doc = read(export_dxf(layout))
    msp = doc.modelspace()
    count = Counter((e.dxf.layer, e.dxftype()) for e in msp)
    # walls: closed outlines with gaps (w1 has 2 windows + 1 door -> 4 pieces; w2 / wk2 one door each)
    walls = [e for e in msp.query('LWPOLYLINE[layer=="A-WALL"]')]
    assert len(walls) == 4 + 2 + 1 + 1 + 1 + 2
    assert all(e.closed for e in walls)
    # doors: leaf line + swing arc per leaf (single, single, double)
    assert count[("A-DOOR", "ARC")] == 4 and count[("A-DOOR", "LINE")] == 4
    # windows: three parallel lines each
    assert count[("A-GLAZ", "LINE")] == 6
    # zones: translucent solid hatch with the zone colour + name text
    hatches = list(msp.query('HATCH[layer=="A-AREA"]'))
    assert len(hatches) == len(layout.zones)
    assert all(h.transparency > 0.5 for h in hatches)
    texts = {e.dxf.text for e in msp.query("TEXT")}
    assert {z.name for z in layout.zones} <= texts
    assert {"Espresso bar", "Kitchen pass", "Entrance"} <= texts
    # dimensions: every wall + width and depth of the room
    dims = list(msp.query("DIMENSION"))
    assert len(dims) == len(layout.walls) + 2
    measured = sorted(round(d.get_measurement(), 3) for d in dims)
    assert 13.8 in measured and 9.8 in measured  # clear room width and depth
    for w in layout.walls:
        assert round(w.length, 3) in measured
    # key points: POINT + label
    assert count[("A-ANNO-TEXT", "POINT")] == len(layout.key_points)
    # every object is a DXF group carrying its id in XDATA
    assert len(doc.groups) == len(layout.objects)
    tagged = [e for e in msp if e.has_xdata("SDT")]
    ids = {t[1].split("=", 1)[1] for e in tagged for t in e.get_xdata("SDT") if t[1].startswith("id=")}
    assert {o.id for o in layout.objects} <= ids and {w.id for w in layout.walls} <= ids


def test_round_and_rotated_objects_columns_stairs() -> None:
    layout = Layout(
        walls=[Wall(id="w1", a=(0, 0), b=(8, 0)), Wall(id="w2", a=(8, 0), b=(8, 6)), Wall(id="w3", a=(8, 6), b=(0, 6)),
               Wall(id="w4", a=(0, 6), b=(0, 0))],
        columns=[Column(id="c1", center=(4, 3), size=(0.4, 0.4), shape="round"),
                 Column(id="c2", center=(2, 3), size=(0.3, 0.5), rotation=0.3)],
        stairs=[Stair(id="s1", polygon=[(6, 1), (7.5, 1), (7.5, 4), (6, 4)], direction=math.pi / 2, steps=10)],
        objects=[LayoutObject(id="o1", category="table", shape="round", position=(2, 1.5), size=(1.0, 1.0, 0.75)),
                 LayoutObject(id="o2", category="table", shape="round", position=(4, 1.5), size=(1.2, 0.7, 0.75),
                              rotation=0.5),
                 LayoutObject(id="o3", library_id="cafe.table_round_4_set", category="table", shape="round",
                              position=(2, 4.5), size=(1.8, 1.8, 0.75), seats=4)],
        key_points=[KeyPoint(id="k1", name="Stage", position=(4, 5))],
    )
    doc = read(export_dxf(layout))
    msp = doc.modelspace()
    assert len(msp.query('CIRCLE[layer=="A-FURN"]')) == 1
    assert len(msp.query('ELLIPSE[layer=="A-FURN"]')) == 1
    assert len(msp.query('CIRCLE[layer=="A-COLS"]')) == 1
    assert len(msp.query('HATCH[layer=="A-COLS"]')) == 2
    assert len(msp.query('LINE[layer=="A-FLOR-STRS"]')) >= 9
    # the round 4-seat set: table outline + 4 chairs as closed polylines in one group
    group = doc.groups.get("SDT_o3")
    assert group is not None and len([e for e in group if e.dxftype() == "LWPOLYLINE"]) == 5
    assert not doc.audit().has_errors


@pytest.mark.parametrize("name", sorted(DEMO_LAYOUTS))
def test_round_trip_through_importer(name: str) -> None:
    layout = DEMO_LAYOUTS[name]()
    result = import_dxf(export_dxf(layout))
    assert result.units == "m" and result.scale_to_m == 1.0
    assert len(result.walls) == len(layout.walls)
    assert sum(w.length for w in result.walls) == pytest.approx(sum(w.length for w in layout.walls), abs=1e-3)
    assert sorted(round(w.length, 3) for w in result.walls) == sorted(round(w.length, 3) for w in layout.walls)
    for w in layout.walls:  # same centre lines (direction may flip) and thickness
        match = [r for r in result.walls
                 if {tuple(np.round(r.a, 3)), tuple(np.round(r.b, 3))} == {tuple(np.round(w.a, 3)),
                                                                          tuple(np.round(w.b, 3))}]
        assert match, f"wall {w.id} not recovered"
        assert match[0].thickness == pytest.approx(w.thickness, abs=1e-3)
    assert len(result.openings) == len(layout.openings)
    assert Counter(o.kind for o in result.openings) == Counter(o.kind for o in layout.openings)
    rmap = {w.id: w for w in result.walls}
    lmap = layout.wall_map()

    def centre(op, walls):
        w = walls[op.wall_id]
        s0, s1 = opening_interval(op, w)
        return np.array(wall_frame(w).at((s0 + s1) / 2))

    for op in layout.openings:
        c = centre(op, lmap)
        close = [r for r in result.openings if r.kind == op.kind and np.linalg.norm(centre(r, rmap) - c) < 0.01]
        assert close, f"opening {op.id} not recovered"
        assert close[0].width == pytest.approx(op.width, abs=1e-3)
        if op.kind == "door":
            assert close[0].swing == op.swing
    assert len(result.rooms) >= 1


def test_glass_walls_survive_the_round_trip() -> None:
    result = import_dxf(export_dxf(office_layout()))
    assert sorted(w.kind for w in result.walls if w.kind == "glass") == ["glass", "glass"]


def test_multi_level_layout_exports_every_level() -> None:
    from app.schemas.layout import Level

    layout = Layout(levels=[Level(id="L0"), Level(id="L1", name="First floor", elevation=3.5)],
                    walls=[Wall(id="a", a=(0, 0), b=(5, 0)), Wall(id="b", level="L1", a=(0, 2), b=(5, 2))])
    doc = read(export_dxf(layout))
    assert len(doc.modelspace().query('LWPOLYLINE[layer=="A-WALL"]')) == 2
