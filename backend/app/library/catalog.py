"""Object libraries by space type (DT-FR-33).

Sizes are footprint sizes in metres (width × depth × height). Table "sets" include their chairs in the
footprint and in ``seats``; bare tables have ``seats = 0`` and loose chairs/stools count 1 each, so capacity
never double counts. ``attributes.chairs`` lists chairs per side in local axes: [bottom −y, right +x, top +y, left −x].
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field


class CategoryProps(BaseModel):
    aisle_check: bool = True       # included in pairwise aisle-width checks
    blocks_walking: bool = True    # removed from walkable floor
    overlay: bool = False          # floor finish (dance floor, runner, rug): never collides, walkable
    service_point: bool = False    # counters / checkouts / desks people queue at
    sightline_target: bool = False
    seating: bool = False          # people sit here (accessibility + occupancy)


CATEGORY_PROPS: dict[str, CategoryProps] = {
    "table": CategoryProps(seating=True),
    "chair": CategoryProps(aisle_check=False, seating=True),
    "stool": CategoryProps(aisle_check=False, seating=True),
    "bench": CategoryProps(aisle_check=False, seating=True),
    "sofa": CategoryProps(seating=True),
    "booth": CategoryProps(seating=True),
    "counter": CategoryProps(service_point=True),
    "checkout": CategoryProps(service_point=True),
    "shelf": CategoryProps(),
    "rack": CategoryProps(),
    "pallet": CategoryProps(),
    "stage": CategoryProps(sightline_target=True),
    "screen": CategoryProps(aisle_check=False, sightline_target=True),
    "floor_finish": CategoryProps(aisle_check=False, blocks_walking=False, overlay=True),
    "fridge": CategoryProps(),
    "display": CategoryProps(),
    "desk": CategoryProps(seating=True),
    "cabinet": CategoryProps(),
    "plant": CategoryProps(aisle_check=False),
    "bin": CategoryProps(aisle_check=False),
    "machine": CategoryProps(),
    "barrier": CategoryProps(aisle_check=False),
    "decor": CategoryProps(aisle_check=False),
    "booth_pod": CategoryProps(seating=True),
    "scan_block": CategoryProps(),
    "other": CategoryProps(),
}

# Classes produced by the 3D object detector (DT-FR-12) → library category.
DETECTION_CLASSES: dict[str, str] = {
    "table": "table", "dining table": "table", "chair": "chair", "stool": "stool", "bench": "bench",
    "sofa": "sofa", "couch": "sofa", "counter": "counter", "bar": "counter", "shelf": "shelf",
    "bookshelf": "shelf", "rack": "rack", "pallet rack": "rack", "pallet": "pallet", "stage": "stage",
    "refrigerator": "fridge", "fridge": "fridge", "display": "display", "display case": "display",
    "desk": "desk", "cabinet": "cabinet", "potted plant": "plant", "plant": "plant", "tv": "screen",
    "screen": "screen", "monitor": "screen", "trash can": "bin", "bin": "bin", "machine": "machine",
    "vending machine": "machine", "checkout": "checkout",
}


def category_props(category: str) -> CategoryProps:
    return CATEGORY_PROPS.get(category, CATEGORY_PROPS["other"])


class LibraryItem(BaseModel):
    id: str
    name: str
    category: str
    space_types: list[str]
    size: tuple[float, float, float]
    shape: Literal["box", "round"] = "box"
    seats: int = 0
    model: str = "box"             # procedural model key used by the 3D viewer
    color: str = "#b9a68f"
    resizable: bool = True
    tags: list[str] = Field(default_factory=list)
    attributes: dict = Field(default_factory=dict)


_FOOD = ["cafe", "restaurant"]
_ALL = ["cafe", "restaurant", "retail", "warehouse", "event", "office", "lobby", "showroom", "other"]
_HOSP = ["cafe", "restaurant", "lobby", "event", "office", "showroom", "other"]


def _i(id: str, name: str, category: str, space_types: list[str], size: tuple[float, float, float], **kw) -> LibraryItem:
    return LibraryItem(id=id, name=name, category=category, space_types=space_types, size=size, **kw)


_ITEMS: list[LibraryItem] = [
    # --- café / restaurant -------------------------------------------------------------------------------
    _i("cafe.table_2top_set", "Square table 70 + 2 chairs", "table", _FOOD, (0.7, 1.6, 0.75), seats=2,
       model="table_set_rect", attributes={"table": [0.7, 0.7], "chairs": [1, 0, 1, 0]}),
    _i("cafe.table_4top_set", "Square table 80 + 4 chairs", "table", _FOOD, (1.7, 1.7, 0.75), seats=4,
       model="table_set_rect", attributes={"table": [0.8, 0.8], "chairs": [1, 1, 1, 1]}),
    _i("cafe.table_6top_set", "Table 160×80 + 6 chairs", "table", _FOOD + ["event"], (1.6, 1.7, 0.75), seats=6,
       model="table_set_rect", attributes={"table": [1.6, 0.8], "chairs": [3, 0, 3, 0]}),
    _i("cafe.table_round_2_set", "Round table Ø70 + 2 chairs", "table", _FOOD, (1.6, 1.6, 0.75), shape="round",
       seats=2, model="table_set_round", attributes={"table": [0.7, 0.7]}),
    _i("cafe.table_round_4_set", "Round table Ø90 + 4 chairs", "table", _FOOD, (1.8, 1.8, 0.75), shape="round",
       seats=4, model="table_set_round", attributes={"table": [0.9, 0.9]}),
    _i("cafe.table_square_70", "Square table 70×70", "table", _FOOD + ["office"], (0.7, 0.7, 0.75), model="table_rect"),
    _i("cafe.table_round_70", "Round table Ø70", "table", _FOOD, (0.7, 0.7, 0.75), shape="round", model="table_round"),
    _i("cafe.table_120x70", "Table 120×70", "table", _FOOD + ["office"], (1.2, 0.7, 0.75), model="table_rect"),
    _i("cafe.high_table", "High table 120×60", "table", _FOOD + ["event"], (1.2, 0.6, 1.05), model="table_rect"),
    _i("cafe.chair", "Chair", "chair", _FOOD + ["event", "office", "lobby"], (0.45, 0.5, 0.85), seats=1, model="chair",
       color="#7a5c43"),
    _i("cafe.bar_stool", "Bar stool", "stool", _FOOD + ["event"], (0.4, 0.4, 0.75), shape="round", seats=1,
       model="stool", color="#3d3a36"),
    _i("cafe.sofa_2", "Sofa, 2 seats", "sofa", _HOSP, (1.5, 0.85, 0.8), seats=2, model="sofa", color="#5a6b7a"),
    _i("cafe.sofa_3", "Sofa, 3 seats", "sofa", _HOSP, (2.1, 0.9, 0.8), seats=3, model="sofa", color="#5a6b7a"),
    _i("cafe.booth_4", "Booth for 4", "booth", _FOOD, (1.8, 1.5, 1.1), seats=4, model="booth", color="#8a4b3c"),
    _i("cafe.counter", "Service counter 3 m", "counter", _FOOD, (3.0, 0.7, 1.05), model="counter", color="#6b5444"),
    _i("cafe.pos_counter", "Cashier / POS counter", "counter", _FOOD + ["retail"], (1.2, 0.6, 1.0), model="counter",
       color="#6b5444", tags=["cashier"]),
    _i("cafe.bar_counter", "Bar counter 4 m", "counter", _FOOD + ["event"], (4.0, 0.6, 1.1), model="counter",
       color="#4f3b2e"),
    _i("cafe.pastry_display", "Pastry display", "display", _FOOD, (1.5, 0.7, 1.3), model="display_case", color="#c9d6df"),
    _i("cafe.fridge_display", "Drinks fridge", "fridge", _FOOD + ["retail"], (0.7, 0.7, 2.0), model="fridge",
       color="#dfe6ea"),
    _i("cafe.kitchen_island", "Kitchen island", "counter", _FOOD, (2.0, 1.0, 0.9), model="counter", color="#9aa3a8",
       tags=["kitchen"]),
    _i("cafe.queue_barrier", "Queue barrier 2 m", "barrier", _ALL, (2.0, 0.08, 1.0), model="stanchion",
       color="#333333"),
    # --- retail ---------------------------------------------------------------------------------------------
    _i("retail.gondola_1200", "Gondola shelf 1.2 m (double)", "shelf", ["retail"], (1.2, 0.9, 1.6), model="shelf",
       color="#e8e6e1", attributes={"double_sided": True, "levels": 5}),
    _i("retail.gondola_3600", "Gondola run 3.6 m (double)", "shelf", ["retail"], (3.6, 0.9, 1.6), model="shelf",
       color="#e8e6e1", attributes={"double_sided": True, "levels": 5}),
    _i("retail.wall_shelf", "Wall shelf 1 m", "shelf", ["retail", "cafe", "office"], (1.0, 0.45, 2.2), model="shelf",
       color="#e8e6e1", attributes={"levels": 6}),
    _i("retail.endcap", "End cap", "shelf", ["retail"], (1.2, 0.5, 1.6), model="shelf", color="#e8e6e1"),
    _i("retail.display_table", "Display table", "display", ["retail", "showroom"], (1.2, 0.8, 0.8), model="table_rect",
       color="#c7b299"),
    _i("retail.clothing_rack", "Clothing rack", "rack", ["retail"], (1.2, 0.5, 1.5), model="clothing_rack",
       color="#9a9a9a"),
    _i("retail.round_rack", "Round clothing rack", "rack", ["retail"], (1.0, 1.0, 1.4), shape="round",
       model="clothing_rack", color="#9a9a9a"),
    _i("retail.checkout", "Checkout counter", "checkout", ["retail"], (1.8, 0.8, 0.95), model="counter",
       color="#5b6770"),
    _i("retail.self_checkout", "Self-checkout kiosk", "checkout", ["retail"], (0.8, 0.8, 1.4), model="kiosk",
       color="#5b6770"),
    _i("retail.fridge", "Upright fridge 1.2 m", "fridge", ["retail"], (1.2, 0.8, 2.0), model="fridge", color="#dfe6ea"),
    _i("retail.freezer_island", "Freezer island", "fridge", ["retail"], (2.0, 1.0, 0.9), model="counter",
       color="#cfd8dc"),
    _i("retail.mannequin", "Mannequin", "decor", ["retail", "showroom"], (0.5, 0.5, 1.8), shape="round",
       model="mannequin", color="#d7ccc8"),
    _i("retail.fitting_room", "Fitting room", "booth_pod", ["retail"], (1.2, 1.2, 2.2), model="booth_pod",
       color="#bcaaa4"),
    _i("retail.security_gate", "Security gate", "barrier", ["retail"], (0.12, 0.5, 1.5), model="gate", color="#9e9e9e"),
    # --- warehouse ------------------------------------------------------------------------------------------
    _i("warehouse.rack_bay", "Pallet rack bay 2.7 m", "rack", ["warehouse"], (2.7, 1.1, 4.5), model="rack",
       color="#e07b39", attributes={"levels": 3, "pick_faces": 6}),
    _i("warehouse.rack_bay_double", "Pallet rack, back-to-back", "rack", ["warehouse"], (2.7, 2.4, 4.5), model="rack",
       color="#e07b39", attributes={"levels": 3, "pick_faces": 12, "double_sided": True}),
    _i("warehouse.shelving", "Picking shelving 1.2 m", "shelf", ["warehouse", "retail"], (1.2, 0.6, 2.0),
       model="shelf", color="#90a4ae", attributes={"levels": 5, "pick_faces": 5}),
    _i("warehouse.pallet", "Pallet 1.2×1.0", "pallet", ["warehouse"], (1.2, 1.0, 0.15), model="pallet",
       color="#c8a165"),
    _i("warehouse.pallet_loaded", "Loaded pallet", "pallet", ["warehouse"], (1.2, 1.0, 1.5), model="pallet_loaded",
       color="#b58e5a"),
    _i("warehouse.packing_station", "Packing station", "counter", ["warehouse"], (2.0, 1.0, 0.9), model="counter",
       color="#78909c", tags=["packing"]),
    _i("warehouse.conveyor", "Conveyor 5 m", "machine", ["warehouse"], (5.0, 0.8, 0.9), model="conveyor",
       color="#607d8b"),
    _i("warehouse.forklift_bay", "Forklift parking", "floor_finish", ["warehouse"], (2.5, 1.4, 0.01),
       model="floor_marking", color="#fbc02d"),
    # --- event / ballroom / wedding hall ---------------------------------------------------------------------
    _i("event.round_table_8", "Round table Ø150 for 8", "table", ["event", "restaurant"], (2.4, 2.4, 0.75),
       shape="round", seats=8, model="table_set_round", color="#f5f1e8", attributes={"table": [1.5, 1.5]}),
    _i("event.round_table_10", "Round table Ø180 for 10", "table", ["event", "restaurant"], (2.7, 2.7, 0.75),
       shape="round", seats=10, model="table_set_round", color="#f5f1e8", attributes={"table": [1.8, 1.8]}),
    _i("event.banquet_6", "Banquet table 180 for 6", "table", ["event"], (1.8, 1.65, 0.75), seats=6,
       model="table_set_rect", color="#f5f1e8", attributes={"table": [1.8, 0.75], "chairs": [3, 0, 3, 0]}),
    _i("event.banquet_8", "Banquet table 240 for 8", "table", ["event"], (2.4, 1.65, 0.75), seats=8,
       model="table_set_rect", color="#f5f1e8", attributes={"table": [2.4, 0.75], "chairs": [4, 0, 4, 0]}),
    _i("event.cocktail_table", "Cocktail table", "table", ["event", "lobby"], (0.6, 0.6, 1.1), shape="round",
       model="table_round", color="#f5f1e8"),
    _i("event.chair_row_10", "Chair row × 10 (theatre)", "chair", ["event"], (5.0, 0.55, 0.9), seats=10,
       model="chair_row", color="#c0a062", attributes={"chairs": 10}),
    _i("event.chair", "Banquet chair", "chair", ["event"], (0.45, 0.5, 0.95), seats=1, model="chair", color="#c0a062"),
    _i("event.stage", "Stage 6×4 m", "stage", ["event"], (6.0, 4.0, 0.6), model="stage", color="#3e2723"),
    _i("event.stage_small", "Stage 4×3 m", "stage", ["event", "lobby"], (4.0, 3.0, 0.4), model="stage",
       color="#3e2723"),
    _i("event.dance_floor", "Dance floor 6×6 m", "floor_finish", ["event"], (6.0, 6.0, 0.02), model="dance_floor",
       color="#1a1a1a"),
    _i("event.aisle_runner", "Aisle runner 1.2×10 m", "floor_finish", ["event"], (1.2, 10.0, 0.01),
       model="floor_marking", color="#b71c1c"),
    _i("event.backdrop", "Backdrop 6 m", "decor", ["event"], (6.0, 0.3, 3.0), model="backdrop", color="#efe6d8"),
    _i("event.pelaminan", "Pelaminan (wedding dais) 8 m", "stage", ["event"], (8.0, 3.0, 3.5), model="pelaminan",
       color="#d4af37", attributes={"view_height": 1.9}),
    _i("event.buffet", "Buffet table 2.4 m", "counter", ["event", "restaurant"], (2.4, 0.75, 0.9), model="counter",
       color="#efebe9", tags=["buffet"]),
    _i("event.registration", "Registration desk", "counter", ["event", "lobby"], (1.8, 0.6, 0.75), model="counter",
       color="#efebe9", tags=["registration"]),
    _i("event.photo_booth", "Photo booth", "booth_pod", ["event"], (2.5, 2.5, 2.5), model="booth_pod",
       color="#ad1457"),
    _i("event.dj_booth", "DJ booth", "counter", ["event"], (2.0, 1.0, 1.1), model="counter", color="#263238"),
    _i("event.screen", "Projection screen 3 m", "screen", ["event", "office"], (3.0, 0.2, 2.5), model="screen",
       color="#fafafa"),
    _i("event.lectern", "Lectern", "decor", ["event"], (0.6, 0.5, 1.2), model="box", color="#5d4037"),
    _i("event.gift_table", "Gift table", "table", ["event"], (1.8, 0.6, 0.75), model="table_rect", color="#efebe9"),
    # --- office ---------------------------------------------------------------------------------------------
    _i("office.desk_set", "Desk 140 + task chair", "desk", ["office"], (1.4, 1.3, 0.75), seats=1, model="desk_set",
       color="#d7ccc8"),
    _i("office.bench_4", "Bench desk for 4", "desk", ["office"], (2.8, 3.0, 0.75), seats=4, model="bench_desk",
       color="#d7ccc8", attributes={"table": [2.8, 1.6], "chairs": [2, 0, 2, 0]}),
    _i("office.desk", "Desk 140×70", "desk", ["office"], (1.4, 0.7, 0.75), model="table_rect", color="#d7ccc8"),
    _i("office.task_chair", "Task chair", "chair", ["office"], (0.6, 0.6, 1.0), shape="round", seats=1,
       model="chair", color="#263238"),
    _i("office.meeting_6", "Meeting table for 6", "table", ["office"], (2.4, 2.1, 0.75), seats=6,
       model="table_set_rect", color="#bcaaa4", attributes={"table": [2.4, 1.2], "chairs": [3, 0, 3, 0]}),
    _i("office.meeting_10", "Meeting table for 10", "table", ["office"], (3.6, 2.1, 0.75), seats=10,
       model="table_set_rect", color="#bcaaa4", attributes={"table": [3.6, 1.2], "chairs": [5, 0, 5, 0]}),
    _i("office.cabinet", "Storage cabinet", "cabinet", ["office", "retail"], (0.8, 0.45, 1.2), model="cabinet",
       color="#eceff1"),
    _i("office.locker", "Locker bank", "cabinet", ["office", "warehouse"], (0.9, 0.5, 1.8), model="cabinet",
       color="#b0bec5"),
    _i("office.phone_booth", "Phone booth", "booth_pod", ["office"], (1.1, 1.1, 2.2), seats=1, model="booth_pod",
       color="#455a64"),
    _i("office.printer", "Printer", "machine", ["office"], (0.6, 0.6, 1.0), model="box", color="#eeeeee"),
    _i("office.reception", "Reception desk", "counter", ["office", "lobby"], (2.4, 0.8, 1.1), model="counter",
       color="#8d6e63", tags=["reception"]),
    _i("office.whiteboard", "Mobile whiteboard", "decor", ["office"], (1.8, 0.1, 1.9), model="screen", color="#ffffff"),
    # --- lobby / hotel / showroom -----------------------------------------------------------------------------
    _i("lobby.reception", "Hotel reception 3 m", "counter", ["lobby"], (3.0, 0.8, 1.1), model="counter",
       color="#5d4037", tags=["reception"]),
    _i("lobby.sofa_set", "Lounge set for 5", "sofa", ["lobby", "office", "showroom"], (2.5, 2.5, 0.8), seats=5,
       model="lounge_set", color="#6d4c41"),
    _i("lobby.armchair", "Armchair", "chair", ["lobby", "office", "cafe"], (0.85, 0.85, 0.8), seats=1, model="sofa",
       color="#8d6e63"),
    _i("lobby.coffee_table", "Coffee table", "table", ["lobby", "office"], (1.2, 0.6, 0.45), model="table_rect",
       color="#4e342e"),
    _i("lobby.kiosk", "Self-service kiosk", "machine", ["lobby", "retail", "cafe"], (0.6, 0.6, 1.5), model="kiosk",
       color="#37474f"),
    _i("lobby.signage", "Digital signage", "screen", ["lobby", "retail", "showroom"], (1.0, 0.3, 2.0), model="screen",
       color="#212121"),
    _i("lobby.plinth", "Display plinth", "display", ["lobby", "showroom", "retail"], (0.8, 0.8, 1.0),
       model="box", color="#fafafa"),
    _i("showroom.car_display", "Vehicle display 4.8 m", "display", ["showroom"], (4.8, 2.0, 1.5), model="car",
       color="#90a4ae"),
    _i("showroom.display_case", "Display case", "display", ["showroom", "retail", "lobby"], (1.5, 0.6, 1.0),
       model="display_case", color="#cfd8dc"),
    # --- common -----------------------------------------------------------------------------------------------
    _i("common.plant", "Planter", "plant", _ALL, (0.5, 0.5, 1.2), shape="round", model="plant", color="#4caf50"),
    _i("common.bin", "Bin", "bin", _ALL, (0.4, 0.4, 0.9), shape="round", model="bin", color="#616161"),
    _i("common.vending", "Vending machine", "machine", _ALL, (1.0, 0.8, 1.85), model="box", color="#c62828"),
    _i("common.atm", "ATM", "machine", ["lobby", "retail", "showroom"], (0.8, 0.8, 1.6), model="kiosk",
       color="#1565c0"),
    _i("common.box", "Custom block", "other", _ALL, (1.0, 1.0, 1.0), model="box", color="#b0bec5"),
    _i("common.rug", "Rug 2×3 m", "floor_finish", _HOSP, (3.0, 2.0, 0.01), model="floor_marking", color="#a1887f"),
]


@lru_cache
def library_index() -> dict[str, LibraryItem]:
    idx = {it.id: it for it in _ITEMS}
    assert len(idx) == len(_ITEMS), "duplicate library ids"
    return idx


def get_item(library_id: str | None) -> LibraryItem | None:
    if not library_id:
        return None
    return library_index().get(library_id)


def items_for(space_type: str | None = None, category: str | None = None) -> list[LibraryItem]:
    out = list(library_index().values())
    if space_type:
        out = [it for it in out if space_type in it.space_types or "other" == space_type]
    if category:
        out = [it for it in out if it.category == category]
    return out


def match_detection(category: str, size: tuple[float, float, float], space_type: str | None = None,
                    max_rel_error: float = 0.35) -> tuple[LibraryItem | None, float, bool]:
    """Best library item for a detected oriented box (DT-FR-13).

    Returns ``(item, score, swapped)`` where ``score`` ∈ [0, 1] (1 = identical size) and ``swapped`` tells the
    caller the item's width/depth axes are rotated 90° relative to the detection. ``item`` is ``None`` when no
    candidate of the same category is within ``max_rel_error`` mean relative size error.
    """
    candidates = [it for it in library_index().values() if it.category == category]
    if space_type:
        preferred = [it for it in candidates if space_type in it.space_types]
        candidates = preferred or candidates
    best: tuple[LibraryItem | None, float, bool] = (None, 0.0, False)
    w, d, h = size
    for it in candidates:
        if it.attributes.get("chairs") is not None or it.model.startswith("table_set") or it.model == "chair_row":
            # Detected tables come without their chairs; never map a bare detection onto a set.
            continue
        iw, idp, ih = it.size
        for swapped, (a, b) in ((False, (iw, idp)), (True, (idp, iw))):
            err = (abs(w - a) / a + abs(d - b) / b + abs(h - ih) / ih) / 3.0
            if it.shape == "round" and abs(w - d) > 0.25 * max(w, d):
                err += 0.15  # elongated detections are unlikely to be round items
            score = max(0.0, 1.0 - err / max_rel_error)
            if err <= max_rel_error and score > best[1]:
                best = (it, score, swapped)
    return best
