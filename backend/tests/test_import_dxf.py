"""DXF import: units, double / single line walls, blocks, openings, layer roles and robustness."""
from __future__ import annotations

import io
import math

import ezdxf
import numpy as np
import pytest

from app.importers import dxf_import
from app.importers.dxf_import import guess_layer_role, import_dxf


def to_bytes(doc: ezdxf.document.Drawing) -> bytes:
    s = io.StringIO()
    doc.write(s)
    return doc.encode(s.getvalue())


def rect(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def double_line_room(doc: ezdxf.document.Drawing, w: float, h: float, t: float, layer: str) -> None:
    """Room drawn the way most CAD plans are: outer and inner closed outlines (centre lines w x h)."""
    msp = doc.modelspace()
    for pts in (rect(-t / 2, -t / 2, w + t / 2, h + t / 2), rect(t / 2, t / 2, w - t / 2, h - t / 2)):
        if doc.dxfversion == "AC1009":  # R12 has no LWPOLYLINE
            msp.add_polyline2d(pts, close=True, dxfattribs={"layer": layer})
        else:
            msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": layer})


def lengths(result) -> list[float]:
    return sorted(round(w.length, 4) for w in result.walls)


def test_millimetre_drawing_is_converted_to_metres() -> None:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    double_line_room(doc, 6000, 4000, 200, "A-WALL")
    r = import_dxf(to_bytes(doc))
    assert r.units == "mm" and r.scale_to_m == pytest.approx(0.001)
    assert lengths(r) == [4.0, 4.0, 6.0, 6.0]
    assert all(w.thickness == pytest.approx(0.2) for w in r.walls)
    assert r.bounds == pytest.approx((-0.1, -0.1, 6.1, 4.1))
    assert len(r.rooms) == 1 and r.rooms[0].name == "Room 1"
    room_area = abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in
                        zip(r.rooms[0].polygon, r.rooms[0].polygon[1:] + r.rooms[0].polygon[:1]))) / 2
    assert room_area == pytest.approx(5.8 * 3.8, rel=1e-3)
    assert not r.warnings


@pytest.mark.parametrize(("code", "scale", "w"), [(5, 0.01, 600.0), (1, 0.0254, 236.2205), (2, 0.3048, 19.685)])
def test_other_insunits(code: int, scale: float, w: float) -> None:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = code
    double_line_room(doc, w, w / 2, 0.2 / scale, "WALL")
    r = import_dxf(to_bytes(doc))
    assert r.scale_to_m == pytest.approx(scale)
    assert max(lengths(r)) == pytest.approx(w * scale, abs=1e-3)


def test_unitless_drawing_guess_and_override() -> None:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0
    double_line_room(doc, 8000, 5000, 150, "DINDING")
    data = to_bytes(doc)
    guessed = import_dxf(data)
    assert guessed.units == "mm" and max(lengths(guessed)) == pytest.approx(8.0)
    assert any("assumed mm" in w for w in guessed.warnings)
    forced = import_dxf(data, unit_override="cm")  # 1.5 m apart: too far to pair, single-line walls
    assert forced.scale_to_m == 0.01 and forced.bounds == pytest.approx((-0.75, -0.75, 80.75, 50.75))
    numeric = import_dxf(data, unit_override=0.001)
    assert max(lengths(numeric)) == pytest.approx(8.0)
    with pytest.raises(ValueError):
        import_dxf(data, unit_override="furlong")
    with pytest.raises(ValueError):
        import_dxf(data, unit_override=-1.0)


def test_double_line_wall_becomes_centre_line() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    msp.add_line((1, 2), (6, 2), dxfattribs={"layer": "TEMBOK"})
    msp.add_line((6, 2.15), (1, 2.15), dxfattribs={"layer": "TEMBOK"})  # reversed direction on purpose
    r = import_dxf(to_bytes(doc))
    assert len(r.walls) == 1
    w = r.walls[0]
    assert w.thickness == pytest.approx(0.15)
    assert w.length == pytest.approx(5.0, abs=1e-6)
    assert {tuple(np.round(w.a, 4)), tuple(np.round(w.b, 4))} == {(1.0, 2.075), (6.0, 2.075)}
    assert w.kind == "wall" and w.source == "imported"


def test_single_line_walls_get_default_thickness() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    doc.modelspace().add_lwpolyline(rect(0, 0, 5, 3), close=True, dxfattribs={"layer": "WALLS"})
    r = import_dxf(to_bytes(doc))
    assert lengths(r) == [3.0, 3.0, 5.0, 5.0]
    assert all(w.thickness == pytest.approx(dxf_import.DEFAULT_THICKNESS) for w in r.walls)
    assert any("single lines" in w for w in r.warnings)


def test_t_junction_with_broken_face_lines_keeps_the_through_wall() -> None:
    """A partition meeting a wall: the through wall's inner face is broken around the partition."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    L = "A-WALL"
    msp.add_line((0, -0.1), (10, -0.1), dxfattribs={"layer": L})        # outer face, continuous
    msp.add_line((0, 0.1), (4.94, 0.1), dxfattribs={"layer": L})        # inner face, left of the partition
    msp.add_line((5.06, 0.1), (10, 0.1), dxfattribs={"layer": L})       # inner face, right of the partition
    msp.add_line((4.94, 0.1), (4.94, 4), dxfattribs={"layer": L})       # partition faces
    msp.add_line((5.06, 0.1), (5.06, 4), dxfattribs={"layer": L})
    r = import_dxf(to_bytes(doc))
    assert lengths(r) == [3.9 + 0.1, 10.0]
    part = next(w for w in r.walls if w.length < 5)
    assert part.thickness == pytest.approx(0.12) and part.kind == "partition"
    assert min(part.a[1], part.b[1]) == pytest.approx(0.0)  # extended to the wall's centre line


def make_door_block(doc: ezdxf.document.Drawing, name: str = "PINTU_90", width: float = 0.9) -> None:
    blk = doc.blocks.new(name)
    blk.add_line((0, 0), (0, width), dxfattribs={"layer": "0"})          # leaf (open)
    blk.add_arc((0, 0), width, 0, 90, dxfattribs={"layer": "0"})         # swing
    blk.add_line((0, 0), (width, 0), dxfattribs={"layer": "0", "linetype": "DASHED"})


def test_block_door_in_wall_gap_is_bridged() -> None:
    doc = ezdxf.new("R2018", setup=["linetypes"])
    doc.header["$INSUNITS"] = 6
    make_door_block(doc)
    msp = doc.modelspace()
    t = 0.2
    # wall along y = 0 from x=0 to x=8 with a 0.9 m gap at x = 3.0 .. 3.9
    for x0, x1 in ((0, 3.0), (3.9, 8)):
        msp.add_lwpolyline(rect(x0, -t / 2, x1, t / 2), close=True, dxfattribs={"layer": "A-WALL"})
    # hinge on the inner face at the left jamb; block on its own layer and rotated
    msp.add_blockref("PINTU_90", (3.0, t / 2), dxfattribs={"layer": "DOORS"})
    r = import_dxf(to_bytes(doc))
    assert len(r.walls) == 1 and r.walls[0].length == pytest.approx(8.0)
    assert len(r.openings) == 1
    op = r.openings[0]
    assert op.kind == "door" and op.width == pytest.approx(0.9) and op.wall_id == r.walls[0].id
    w = r.walls[0]
    centre = np.array(w.a) + (np.array(w.b) - np.array(w.a)) / w.length * op.offset
    assert centre == pytest.approx([3.45, 0.0], abs=1e-6)
    assert r.stats["blocks"] == 1


def test_rotated_door_block_on_continuous_wall_by_block_name() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    make_door_block(doc, "DOOR-SINGLE", 0.8)
    msp = doc.modelspace()
    msp.add_lwpolyline(rect(-0.1, 0, 0.1, 6), close=True, dxfattribs={"layer": "WALL"})  # vertical wall x=0
    # door drawn over the continuous wall, rotated 90° (leaf along -x), block layer "0" inherits "FURN"? no: "0"
    msp.add_blockref("DOOR-SINGLE", (0.1, 2.0), dxfattribs={"layer": "0", "rotation": 90})
    r = import_dxf(to_bytes(doc))
    assert len(r.walls) == 1
    assert len(r.openings) == 1 and r.openings[0].kind == "door"
    assert r.openings[0].width == pytest.approx(0.8)
    assert r.openings[0].offset == pytest.approx(2.4) or r.openings[0].offset == pytest.approx(6 - 2.4)


def test_windows_and_passages_in_gaps() -> None:
    doc = ezdxf.new("R2018", setup=["linetypes"])
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    t = 0.2
    for x0, x1 in ((0, 2), (4, 6), (7.5, 10)):
        msp.add_lwpolyline(rect(x0, -t / 2, x1, t / 2), close=True, dxfattribs={"layer": "DINDING"})
    for y in (-0.1, 0.0, 0.1):  # window 2..4
        msp.add_line((2, y), (4, y), dxfattribs={"layer": "JENDELA"})
    for y in (-0.1, 0.1):       # passage 6..7.5 with dashed header lines
        msp.add_line((6, y), (7.5, y), dxfattribs={"layer": "PINTU", "linetype": "DASHED"})
    r = import_dxf(to_bytes(doc))
    assert len(r.walls) == 1 and r.walls[0].length == pytest.approx(10.0)
    kinds = sorted((o.kind, round(o.width, 3)) for o in r.openings)
    assert kinds == [("opening", 1.5), ("window", 2.0)]
    win = next(o for o in r.openings if o.kind == "window")
    assert win.sill == pytest.approx(0.9) and win.swing == "none"


def test_layer_roles_english_and_indonesian() -> None:
    assert guess_layer_role("A-WALL")[0] == "wall"
    assert guess_layer_role("A-WALL-GLAZ") == ("wall", "glass")
    assert guess_layer_role("DINDING BATA") == ("wall", "wall")
    assert guess_layer_role("Tembok_150")[0] == "wall"
    assert guess_layer_role("A-DOOR")[0] == "door"
    assert guess_layer_role("PINTU")[0] == "door"
    assert guess_layer_role("JENDELA")[0] == "window"
    assert guess_layer_role("A-GLAZ")[0] == "window"
    assert guess_layer_role("KOLOM")[0] == "column"
    assert guess_layer_role("S-COLS")[0] == "column"
    assert guess_layer_role("MEBEL")[0] == "furniture"
    assert guess_layer_role("A-FURN")[0] == "furniture"
    assert guess_layer_role("A-ANNO-DIMS")[0] == "annotation"
    assert guess_layer_role("A-WALL-PATT")[0] == "annotation"  # hatch patterns are never walls
    assert guess_layer_role("A-FLOR-HRAL") == ("wall", "railing")
    assert guess_layer_role("0")[0] == "other"


def test_layers_report_and_explicit_wall_layers() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    for y in (0.0, 0.2):
        msp.add_line((0, y), (5, y), dxfattribs={"layer": "MY-LINES"})
    msp.add_line((0, 3), (5, 3), dxfattribs={"layer": "A-WALL"})
    msp.add_text("hello", dxfattribs={"layer": "NOTES"})
    guessed = import_dxf(to_bytes(doc))
    roles = {layer.name: layer.guessed_role for layer in guessed.layers}
    assert roles == {"MY-LINES": "other", "A-WALL": "wall", "NOTES": "annotation"}
    assert len(guessed.walls) == 1 and guessed.walls[0].a[1] == pytest.approx(3.0)
    explicit = import_dxf(to_bytes(doc), wall_layers=["my-*"])
    assert len(explicit.walls) == 1 and explicit.walls[0].thickness == pytest.approx(0.2)
    assert {layer.name: layer.guessed_role for layer in explicit.layers}["A-WALL"] == "other"


def test_columns_and_room_names() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    double_line_room(doc, 10, 6, 0.2, "A-WALL")
    msp = doc.modelspace()
    msp.add_circle((3, 3), 0.2, dxfattribs={"layer": "KOLOM"})
    msp.add_lwpolyline(rect(6.8, 2.8, 7.2, 3.2), close=True, dxfattribs={"layer": "KOLOM"})
    msp.add_text("RUANG RAPAT", height=0.3, dxfattribs={"layer": "A-ANNO-TEXT", "insert": (4, 4)})
    msp.add_text("24 m2", height=0.5, dxfattribs={"layer": "A-ANNO-TEXT", "insert": (4, 2)})
    r = import_dxf(to_bytes(doc))
    assert sorted(c.shape for c in r.columns) == ["rect", "round"]
    rect_col = next(c for c in r.columns if c.shape == "rect")
    assert rect_col.size == pytest.approx((0.4, 0.4)) and rect_col.center == pytest.approx((7.0, 3.0))
    assert [room.name for room in r.rooms] == ["RUANG RAPAT"]


def test_bulged_polyline_is_flattened() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    # semicircular single-line wall of radius 2 (bulge 1) plus a straight closing line
    doc.modelspace().add_lwpolyline([(0, 0, 0, 0, 1.0), (4, 0, 0, 0, 0)], format="xyseb",
                                    dxfattribs={"layer": "WALL"})
    r = import_dxf(to_bytes(doc))
    total = sum(w.length for w in r.walls)
    assert total == pytest.approx(math.pi * 2, rel=0.02)


@pytest.mark.parametrize("data", [b"", b"   \n", b"garbage that is not a dxf", b"\x89PNG\r\n\x1a\n" + bytes(64),
                                  b"%PDF-1.7\n...", b"AC1032" + bytes(100), bytes(range(256)) * 4])
def test_garbage_raises_value_error(data: bytes) -> None:
    with pytest.raises(ValueError):
        import_dxf(data)


def test_dwg_gets_a_clear_message() -> None:
    with pytest.raises(ValueError, match="DWG"):
        import_dxf(b"AC1027" + bytes(200))


def test_empty_drawing_returns_warnings() -> None:
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    r = import_dxf(to_bytes(doc))
    assert r.walls == [] and "no walls were found in the drawing" in r.warnings


def test_entity_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dxf_import, "MAX_ENTITIES", 50)
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    for k in range(200):
        msp.add_line((0, k), (1, k), dxfattribs={"layer": "A-WALL"})
    r = import_dxf(to_bytes(doc))
    assert r.stats["entities"] == 50
    assert any("more than 50" in w for w in r.warnings)


def test_binary_dxf_and_r12() -> None:
    doc = ezdxf.new("R12")  # R12 has no $INSUNITS: units are guessed from the extents (metres here)
    double_line_room(doc, 5, 4, 0.2, "WALL")
    s = io.BytesIO()
    doc.write(s, fmt="bin")
    r = import_dxf(s.getvalue())
    assert lengths(r) == [4.0, 4.0, 5.0, 5.0]
    assert r.units == "m" and any("assumed m" in w for w in r.warnings)
