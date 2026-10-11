"""GLB export: container structure, accessor bounds, geometry sanity and trimesh compatibility."""
from __future__ import annotations

import io
import json
import math
import struct

import numpy as np
import pytest
import trimesh

from app.demo_layouts import DEMO_LAYOUTS, cafe_layout
from app.exporters import gltf
from app.exporters.gltf import export_glb
from app.schemas.layout import Layout, LayoutObject, Opening, Wall, Zone

COMPONENT_SIZE = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
TYPE_COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
NP_DTYPE = {5123: np.uint16, 5125: np.uint32, 5126: np.float32}


def parse_glb(data: bytes) -> tuple[dict, bytes]:
    """Validate the GLB container and return (JSON document, BIN chunk)."""
    assert len(data) >= 20 and len(data) % 4 == 0
    magic, version, length = struct.unpack("<III", data[:12])
    assert magic == 0x46546C67 and version == 2 and length == len(data)
    json_len, json_type = struct.unpack("<II", data[12:20])
    assert json_type == 0x4E4F534A and json_len % 4 == 0
    doc = json.loads(data[20:20 + json_len].decode("utf-8"))
    rest = data[20 + json_len:]
    binary = b""
    if rest:
        bin_len, bin_type = struct.unpack("<II", rest[:8])
        assert bin_type == 0x004E4942 and bin_len % 4 == 0 and bin_len == len(rest) - 8
        binary = rest[8:8 + bin_len]
    return doc, binary


def accessor_array(doc: dict, binary: bytes, index: int) -> np.ndarray:
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    n = TYPE_COUNT[acc["type"]]
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    arr = np.frombuffer(binary, dtype=NP_DTYPE[acc["componentType"]], count=acc["count"] * n, offset=start)
    return arr.reshape(acc["count"], n) if n > 1 else arr


def check_document(doc: dict, binary: bytes) -> dict[str, int]:
    assert doc["asset"]["version"] == "2.0"
    assert doc["scenes"][doc["scene"]]["nodes"]
    buf_len = doc["buffers"][0]["byteLength"]
    assert buf_len <= len(binary)
    for view in doc["bufferViews"]:
        off = view.get("byteOffset", 0)
        assert off % 4 == 0
        assert off + view["byteLength"] <= buf_len
        assert view["target"] in (34962, 34963)
    for acc in doc["accessors"]:
        view = doc["bufferViews"][acc["bufferView"]]
        need = acc["count"] * TYPE_COUNT[acc["type"]] * COMPONENT_SIZE[acc["componentType"]]
        assert acc["count"] > 0
        assert acc.get("byteOffset", 0) + need <= view["byteLength"]
    totals = {"vertices": 0, "triangles": 0}
    for mesh in doc["meshes"]:
        for prim in mesh["primitives"]:
            assert prim["mode"] == 4
            assert 0 <= prim["material"] < len(doc["materials"])
            pos_acc = doc["accessors"][prim["attributes"]["POSITION"]]
            pos = accessor_array(doc, binary, prim["attributes"]["POSITION"])
            nrm = accessor_array(doc, binary, prim["attributes"]["NORMAL"])
            idx = accessor_array(doc, binary, prim["indices"])
            assert pos.shape == nrm.shape and len(pos) == pos_acc["count"]
            # min / max must equal the actual float32 data
            np.testing.assert_allclose(pos_acc["min"], pos.min(axis=0), rtol=0, atol=1e-6)
            np.testing.assert_allclose(pos_acc["max"], pos.max(axis=0), rtol=0, atol=1e-6)
            assert np.all(np.isfinite(pos)) and np.all(np.isfinite(nrm))
            np.testing.assert_allclose(np.linalg.norm(nrm, axis=1), 1.0, atol=1e-4)
            assert len(idx) % 3 == 0 and int(idx.max()) < len(pos)
            idx_acc = doc["accessors"][prim["indices"]]
            if idx_acc["componentType"] == 5123:
                assert len(pos) < 65535
            totals["vertices"] += len(pos)
            totals["triangles"] += len(idx) // 3
    for node in doc["nodes"]:
        if "mesh" in node:
            assert 0 <= node["mesh"] < len(doc["meshes"])
        for child in node.get("children", []):
            assert 0 <= child < len(doc["nodes"])
        if "rotation" in node:
            assert math.isclose(float(np.linalg.norm(node["rotation"])), 1.0, abs_tol=1e-6)
    return totals


@pytest.mark.parametrize("name", sorted(DEMO_LAYOUTS))
def test_glb_structure_and_extras(name: str) -> None:
    layout = DEMO_LAYOUTS[name]()
    data = export_glb(layout, include_ceiling=True)
    doc, binary = parse_glb(data)
    totals = check_document(doc, binary)
    # every box has at least 24 vertices; walls, floor and zones add more
    assert totals["vertices"] >= 24 * len({(o.library_id, o.size) for o in layout.objects})
    assert totals["triangles"] > 12 * len(layout.walls)

    nodes = doc["nodes"]
    by_id = {n["extras"]["id"]: n for n in nodes if "extras" in n and "id" in n["extras"]}
    for o in layout.objects:
        ex = by_id[o.id]["extras"]
        assert ex["type"] == "object" and ex["category"] == o.category and ex["library_id"] == o.library_id
        if o.label:
            assert ex["label"] == o.label
    for w in layout.walls:
        ex = by_id[w.id]["extras"]
        assert ex["type"] == "wall" and ex["kind"] == w.kind
    for z in layout.zones:
        assert by_id[z.id]["extras"]["type"] == "zone"
    assert any(n["name"] == "Ceiling" for n in nodes)
    assert doc["asset"]["extras"]["units"] == "m"


@pytest.mark.parametrize("name", sorted(DEMO_LAYOUTS))
def test_trimesh_loads_every_demo(name: str) -> None:
    layout = DEMO_LAYOUTS[name]()
    scene = trimesh.load(io.BytesIO(export_glb(layout)), file_type="glb")
    assert isinstance(scene, trimesh.Scene)
    assert len(scene.geometry) > 0
    mesh = scene.to_geometry() if hasattr(scene, "to_geometry") else scene.dump(concatenate=True)
    assert len(mesh.vertices) > 100
    lo, hi = mesh.bounds
    xs = [p[0] for w in layout.walls for p in (w.a, w.b)]
    ys = [p[1] for w in layout.walls for p in (w.a, w.b)]
    max_t = max(w.thickness for w in layout.walls)
    # x maps to x, plan y maps to -z, height to +y
    assert lo[0] == pytest.approx(min(xs) - max_t / 2, abs=0.01)
    assert hi[0] == pytest.approx(max(xs) + max_t / 2, abs=0.01)
    assert -hi[2] == pytest.approx(min(ys) - max_t / 2, abs=0.01)
    assert -lo[2] == pytest.approx(max(ys) + max_t / 2, abs=0.01)
    top = max([w.height for w in layout.walls] + [o.elevation + o.size[2] for o in layout.objects])
    assert hi[1] == pytest.approx(top, abs=0.01)
    assert lo[1] == pytest.approx(-gltf.FLOOR_THICKNESS, abs=1e-6)


def test_object_node_transform_follows_axis_mapping() -> None:
    layout = Layout(
        walls=[Wall(id="w", a=(0, 0), b=(5, 0))],
        objects=[LayoutObject(id="o1", category="table", position=(3.0, 2.0), rotation=math.pi / 2,
                              elevation=0.4, size=(1.2, 0.6, 0.75), label="Desk")],
    )
    doc, binary = parse_glb(export_glb(layout))
    node = next(n for n in doc["nodes"] if n.get("extras", {}).get("id") == "o1")
    assert node["translation"] == pytest.approx([3.0, 0.4, -2.0])
    assert node["rotation"] == pytest.approx([0.0, math.sin(math.pi / 4), 0.0, math.cos(math.pi / 4)])
    assert node["name"] == "Desk"
    prim = doc["meshes"][node["mesh"]]["primitives"][0]
    acc = doc["accessors"][prim["attributes"]["POSITION"]]
    # local box: width along x, height along +y, depth along z
    assert acc["min"] == pytest.approx([-0.6, 0.0, -0.3], abs=1e-6)
    assert acc["max"] == pytest.approx([0.6, 0.75, 0.3], abs=1e-6)


def test_walls_are_cut_at_openings() -> None:
    layout = cafe_layout()
    doc, binary = parse_glb(export_glb(layout))
    node = next(n for n in doc["nodes"] if n.get("extras", {}).get("id") == "w1")
    solid = doc["meshes"][node["mesh"]]["primitives"][0]
    pos = accessor_array(doc, binary, solid["attributes"]["POSITION"])
    tris = pos[accessor_array(doc, binary, solid["indices"]).reshape(-1, 3)]
    centroids = tris.mean(axis=1)  # glTF coordinates: x, height, -y
    # door_main on w1: offset 7.0, width 1.2, height 2.1 -> no solid below the header
    in_door = (np.abs(centroids[:, 0] - 7.0) < 0.55) & (centroids[:, 1] < 2.05) & (np.abs(centroids[:, 2]) < 0.09)
    assert not np.any(in_door)
    # win_1: offset 2.5, width 3.0, sill 0.9, height 1.6 -> void between 0.9 and 2.5 m, solid sill below
    in_window = (np.abs(centroids[:, 0] - 2.5) < 1.45) & (centroids[:, 1] > 0.95) & (centroids[:, 1] < 2.45) & \
        (np.abs(centroids[:, 2]) < 0.09)
    assert not np.any(in_window)
    sill_top = (np.abs(centroids[:, 0] - 2.5) < 1.45) & (np.abs(centroids[:, 1] - 0.9) < 1e-6)
    assert np.any(sill_top)
    # the window glass pane is a second primitive with a transparent material
    pane = doc["meshes"][node["mesh"]]["primitives"][1]
    assert doc["materials"][pane["material"]]["alphaMode"] == "BLEND"


def test_concave_floor_with_hole_is_triangulated_exactly() -> None:
    from shapely.geometry import Polygon

    poly = Polygon([(0, 0), (10, 0), (10, 10), (5, 5), (0, 10)], [[(1, 1), (2, 1), (2, 2), (1, 2)]])
    tris = gltf._triangulate(poly)
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    area2 = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    assert np.all(area2 > 0)  # counter-clockwise
    assert float(area2.sum() / 2) == pytest.approx(poly.area)


def test_uint32_indices_for_large_primitives() -> None:
    md = gltf._MeshData()
    n = 70_000
    pos = np.random.default_rng(0).random((n, 3))
    md.add(pos, np.tile([0.0, 0.0, 1.0], (n, 1)), np.arange(n - n % 3).reshape(-1, 3))
    writer = gltf._GlbWriter()
    mat = writer.material("m", (0.5, 0.5, 0.5))
    mesh = writer.mesh("big", [(md, mat)])
    root = writer.node("root", mesh=mesh)
    doc, binary = parse_glb(writer.to_glb(scene_name="t", roots=[root], asset_extras={}))
    check_document(doc, binary)
    assert doc["accessors"][doc["meshes"][0]["primitives"][0]["indices"]]["componentType"] == 5125
    scene = trimesh.load(io.BytesIO(writer.to_glb(scene_name="t", roots=[root], asset_extras={})), file_type="glb")
    assert sum(len(g.vertices) for g in scene.geometry.values()) > 0


def test_flags_and_empty_layout() -> None:
    layout = cafe_layout()
    doc, _ = parse_glb(export_glb(layout, include_zones=False, title="Option B"))
    assert not any(n.get("extras", {}).get("type") == "zone" for n in doc["nodes"])
    assert not any(n["name"] == "Ceiling" for n in doc["nodes"])
    assert doc["scenes"][0]["name"] == "Option B"

    empty = parse_glb(export_glb(Layout()))[0]
    assert "meshes" not in empty and "buffers" not in empty
    assert empty["nodes"][0]["extras"]["type"] == "layout"


def test_round_objects_glass_and_unicode_names() -> None:
    layout = Layout(
        walls=[Wall(id="g1", a=(0, 0), b=(4, 0), kind="glass", thickness=0.1),
               Wall(id="r1", a=(0, 2), b=(4, 2), kind="railing", height=1.1)],
        openings=[Opening(id="d1", wall_id="g1", offset=2.0, width=0.9)],
        zones=[Zone(id="z1", name="Área café → bar", polygon=[(0, 0), (4, 0), (4, 2), (0, 2)], kind="seating")],
        objects=[LayoutObject(id="t1", category="table", shape="round", position=(2, 1), size=(1.2, 0.8, 0.75),
                              label="Meja Ø120")],
    )
    data = export_glb(layout)
    doc, binary = parse_glb(data)
    check_document(doc, binary)
    names = {n["name"] for n in doc["nodes"]}
    assert "Meja Ø120" in names and "Zone Área café → bar" in names
    glass_node = next(n for n in doc["nodes"] if n.get("extras", {}).get("id") == "g1")
    mat = doc["materials"][doc["meshes"][glass_node["mesh"]]["primitives"][0]["material"]]
    assert mat.get("alphaMode") == "BLEND" and mat.get("doubleSided") is True
    scene = trimesh.load(io.BytesIO(data), file_type="glb")
    assert len(scene.geometry) >= 4


def test_stairs_columns_and_only_used_materials() -> None:
    from app.schemas.layout import Column, Stair

    layout = Layout(
        walls=[Wall(id="w", a=(0, 0), b=(6, 0))],
        columns=[Column(id="c1", center=(2, 2), size=(0.4, 0.4)), Column(id="c2", center=(4, 2), shape="round")],
        stairs=[Stair(id="s1", polygon=[(1, 3), (2.2, 3), (2.2, 6), (1, 6)], direction=math.pi / 2, steps=12,
                      rise=3.0)],
    )
    doc, binary = parse_glb(export_glb(layout))
    check_document(doc, binary)
    stair = next(n for n in doc["nodes"] if n.get("extras", {}).get("id") == "s1")
    pos = accessor_array(doc, binary, doc["meshes"][stair["mesh"]]["primitives"][0]["attributes"]["POSITION"])
    assert float(pos[:, 1].max()) == pytest.approx(3.0)               # top step at the full rise
    assert len(np.unique(np.round(pos[:, 1], 4))) == 13                 # floor + 12 step heights
    used = {p["material"] for m in doc["meshes"] for p in m["primitives"]}
    assert used == set(range(len(doc["materials"])))                    # no unused materials
    assert {m["name"] for m in doc["materials"]} == {"Floor", "Walls", "Columns", "Stairs"}
