"""Realistic sample layouts per space type (seed data, tests and templates).

Each baseline is laid out to pass the default constraint checks for its space type.
"""
from __future__ import annotations

import math

from .library.catalog import get_item
from .schemas.layout import (
    KeyPoint, Layout, LayoutObject, Opening, Room, Wall, Zone, default_constraints,
)

T = 0.2  # exterior wall thickness


def place(library_id: str, x: float, y: float, rotation: float = 0.0, **kw) -> LayoutObject:
    it = get_item(library_id)
    if it is None:
        raise KeyError(library_id)
    return LayoutObject(library_id=library_id, category=it.category, position=(x, y), rotation=rotation,
                        size=it.size, shape=it.shape, seats=it.seats, label=kw.pop("label", None), **kw)


def rect_shell(w: float, h: float, t: float = T, prefix: str = "w") -> tuple[list[Wall], Room]:
    walls = [
        Wall(id=f"{prefix}1", a=(0, 0), b=(w, 0), thickness=t),
        Wall(id=f"{prefix}2", a=(w, 0), b=(w, h), thickness=t),
        Wall(id=f"{prefix}3", a=(w, h), b=(0, h), thickness=t),
        Wall(id=f"{prefix}4", a=(0, h), b=(0, 0), thickness=t),
    ]
    i = t / 2
    room = Room(id="room_main", name="Main", polygon=[(i, i), (w - i, i), (w - i, h - i), (i, h - i)])
    return walls, room


def rect(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def cafe_layout() -> Layout:
    W, H = 14.0, 10.0
    walls, room = rect_shell(W, H)
    walls += [
        Wall(id="wk1", a=(0, 7), b=(4.5, 7), thickness=0.12, kind="partition"),
        Wall(id="wk2", a=(4.5, 7), b=(4.5, 10), thickness=0.12, kind="partition"),
    ]
    openings = [
        Opening(id="door_main", wall_id="w1", offset=7.0, width=1.2, is_entrance=True, is_exit=True, swing="out"),
        Opening(id="door_fire", wall_id="w2", offset=8.5, width=0.9, is_exit=True, swing="out"),
        Opening(id="door_kitchen", wall_id="wk2", offset=1.0, width=0.9, swing="double"),
        Opening(id="win_1", wall_id="w1", offset=2.5, width=3.0, kind="window", height=1.6, sill=0.9),
        Opening(id="win_2", wall_id="w1", offset=11.5, width=3.0, kind="window", height=1.6, sill=0.9),
    ]
    objects = [
        place("cafe.counter", 7.2, 8.6, label="Espresso bar"),
        place("cafe.pos_counter", 9.3, 8.6, label="Cashier"),
        place("cafe.pastry_display", 10.65, 8.6, label="Pastry display"),
        place("cafe.fridge_display", 13.4, 9.5, label="Drinks fridge"),
        place("cafe.kitchen_island", 2.2, 8.5, label="Kitchen island"),
        place("common.plant", 0.5, 6.4),
    ]
    for x in (1.2, 3.9, 9.3, 12.0):
        for y in (2.5, 5.1):
            objects.append(place("cafe.table_4top_set", x, y))
    lay = Layout(
        space_type="cafe", rooms=[room], walls=walls, openings=openings, objects=objects,
        constraints=default_constraints("cafe"),
        key_points=[
            KeyPoint(id="kp_entrance", name="Entrance", kind="entrance", position=(7.0, 0.6)),
            KeyPoint(id="kp_kitchen", name="Kitchen pass", kind="kitchen", position=(3.6, 8.0)),
            KeyPoint(id="kp_counter", name="Order point", kind="counter", position=(9.3, 7.9)),
        ],
        zones=[
            Zone(id="z_seating", name="Seating", kind="seating", polygon=rect(0.1, 1.5, 13.9, 6.5), color="#7cb342"),
            Zone(id="z_queue", name="Order queue", kind="queue", polygon=rect(8.5, 6.6, 10.4, 8.2), color="#fb8c00"),
            Zone(id="z_kitchen", name="Kitchen", kind="kitchen", polygon=rect(0.1, 7.06, 4.44, 9.9), color="#8d6e63"),
            Zone(id="z_entrance", name="Entrance", kind="entrance", polygon=rect(5.8, 0.1, 8.2, 1.5), color="#42a5f5"),
        ],
        metadata={"demo": True, "name": "Kopi Senja café"},
    )
    return lay


def event_layout() -> Layout:
    W, H = 30.0, 20.0
    walls, room = rect_shell(W, H, t=0.3)
    openings = [
        Opening(id="door_main", wall_id="w1", offset=15.0, width=2.4, is_entrance=True, is_exit=True, swing="double"),
        Opening(id="exit_left", wall_id="w4", offset=5.0, width=1.2, is_exit=True, swing="out"),
        Opening(id="exit_right", wall_id="w2", offset=15.0, width=1.2, is_exit=True, swing="out"),
        Opening(id="door_service", wall_id="w3", offset=26.0, width=1.2, swing="double"),
    ]
    objects = [
        place("event.pelaminan", 15.0, 18.3, label="Pelaminan"),
        place("event.dance_floor", 15.0, 12.5),
        place("event.registration", 12.6, 0.5, label="Registration"),
    ]
    for x in (22.5, 24.9, 27.3):
        objects.append(place("event.buffet", x, 19.4, label="Buffet"))
    rows = {1.6: (3.8, 7.7, 11.6), 28.4: (3.8, 7.7, 11.6), 5.5: (3.8, 7.7, 11.6, 15.5),
            24.5: (3.8, 7.7, 11.6, 15.5), 9.4: (3.8, 7.7, 11.6), 20.6: (3.8, 7.7, 11.6)}
    n = 0
    for x, ys in rows.items():
        for y in ys:
            n += 1
            objects.append(place("event.round_table_10", x, y, label=f"Table {n}"))
    return Layout(
        space_type="event", rooms=[room], walls=walls, openings=openings, objects=objects,
        constraints=default_constraints("event"),
        key_points=[
            KeyPoint(id="kp_entrance", name="Main entrance", kind="entrance", position=(15.0, 0.8)),
            KeyPoint(id="kp_kitchen", name="Service door", kind="kitchen", position=(4.0, 19.3)),
            KeyPoint(id="kp_stage", name="Pelaminan", kind="stage", position=(15.0, 17.5)),
            KeyPoint(id="kp_registration", name="Registration", kind="registration", position=(12.6, 1.3)),
        ],
        zones=[
            Zone(id="z_reg_queue", name="Registration queue", kind="queue", polygon=rect(10.0, 1.0, 15.0, 2.4),
                 color="#fb8c00"),
            Zone(id="z_buffet", name="Buffet", kind="service", polygon=rect(21.0, 17.0, 29.8, 19.0), color="#8e24aa"),
            Zone(id="z_dance", name="Dance floor", kind="dance_floor", polygon=rect(12.0, 9.5, 18.0, 15.5),
                 color="#3949ab"),
        ],
        metadata={"demo": True, "name": "Grand Ballroom (wedding)"},
    )


def retail_layout() -> Layout:
    W, H = 20.0, 15.0
    walls, room = rect_shell(W, H)
    openings = [
        Opening(id="door_main", wall_id="w1", offset=4.0, width=2.0, is_entrance=True, is_exit=True, swing="sliding"),
        Opening(id="exit_back", wall_id="w3", offset=2.0, width=1.0, is_exit=True, swing="out"),
    ]
    objects = []
    for i, x in enumerate((8.5, 11.0, 13.5)):
        objects.append(place("retail.checkout", x, 2.4, rotation=math.pi / 2, label=f"Checkout {i + 1}"))
    objects += [place("retail.self_checkout", 16.4, 2.0), place("retail.self_checkout", 17.2, 2.0)]
    for x in (6.4, 11.4):
        for y in (6.0, 8.2, 10.4):
            objects.append(place("retail.gondola_3600", x, y))
    for k in range(8):
        objects.append(place("retail.wall_shelf", 0.325, 5.0 + k, rotation=math.pi / 2))
    for k in range(5):
        objects.append(place("retail.fridge", 6.0 + 1.2 * k, 14.5))
    objects += [place("retail.display_table", 16.0, 5.0), place("retail.display_table", 16.0, 8.0)]
    return Layout(
        space_type="retail", rooms=[room], walls=walls, openings=openings, objects=objects,
        constraints=default_constraints("retail"),
        key_points=[
            KeyPoint(id="kp_entrance", name="Entrance", kind="entrance", position=(4.0, 0.6)),
            KeyPoint(id="kp_checkout", name="Checkouts", kind="checkout", position=(11.0, 1.0)),
        ],
        zones=[
            Zone(id="z_queue", name="Checkout queue", kind="queue", polygon=rect(7.5, 3.4, 15.0, 4.9), color="#fb8c00"),
            Zone(id="z_aisles", name="Grocery aisles", kind="display", polygon=rect(4.0, 5.0, 14.0, 11.5),
                 color="#26a69a"),
        ],
        metadata={"demo": True, "name": "Mini market"},
    )


def warehouse_layout() -> Layout:
    W, H = 40.0, 25.0
    walls, room = rect_shell(W, H, t=0.3)
    openings = [
        Opening(id="dock_1", wall_id="w1", offset=8.0, width=3.0, height=4.0, kind="opening", swing="none"),
        Opening(id="dock_2", wall_id="w1", offset=14.0, width=3.0, height=4.0, kind="opening", swing="none"),
        Opening(id="dock_3", wall_id="w1", offset=20.0, width=3.0, height=4.0, kind="opening", swing="none"),
        Opening(id="door_staff", wall_id="w1", offset=30.0, width=1.0, is_entrance=True, is_exit=True, swing="out"),
        Opening(id="exit_back", wall_id="w3", offset=5.0, width=1.0, is_exit=True, swing="out"),
    ]
    objects = []
    for r, y in enumerate((8.0, 13.0, 18.0)):
        for k in range(10):
            objects.append(place("warehouse.rack_bay_double", 6.35 + 2.7 * k, y, label=f"Rack {chr(65 + r)}{k + 1:02d}"))
    objects += [
        place("warehouse.packing_station", 35.5, 3.2, label="Packing 1"),
        place("warehouse.packing_station", 35.5, 4.2, label="Packing 2"),
        place("warehouse.conveyor", 26.0, 3.5),
        place("warehouse.pallet_loaded", 8.0, 3.5), place("warehouse.pallet_loaded", 9.2, 3.5),
    ]
    for walls_ in walls:
        walls_.height = 8.0
    return Layout(
        space_type="warehouse", rooms=[room], walls=walls, openings=openings, objects=objects,
        constraints=default_constraints("warehouse"),
        key_points=[
            KeyPoint(id="kp_packing", name="Packing", kind="packing", position=(35.5, 5.6)),
            KeyPoint(id="kp_dock", name="Dock 2", kind="dock", position=(14.0, 1.0)),
            KeyPoint(id="kp_entrance", name="Staff door", kind="entrance", position=(30.0, 0.6)),
        ],
        zones=[
            Zone(id="z_pick", name="Picking", kind="picking", polygon=rect(4.5, 6.0, 33.0, 20.0), color="#ffb300"),
            Zone(id="z_pack", name="Packing", kind="packing", polygon=rect(33.5, 1.0, 38.5, 6.0), color="#5e35b1"),
            Zone(id="z_stage", name="Dock staging", kind="storage", polygon=rect(5.0, 1.5, 23.0, 5.5), color="#78909c"),
        ],
        metadata={"demo": True, "name": "Cikarang DC"},
    )


def office_layout() -> Layout:
    W, H = 18.0, 12.0
    walls, room = rect_shell(W, H)
    walls += [
        Wall(id="wm1", a=(13, 6), b=(13, 12), thickness=0.12, kind="glass"),
        Wall(id="wm2", a=(13, 6), b=(18, 6), thickness=0.12, kind="glass"),
    ]
    openings = [
        Opening(id="door_main", wall_id="w1", offset=2.0, width=1.0, is_entrance=True, is_exit=True, swing="in"),
        Opening(id="exit_side", wall_id="w2", offset=4.5, width=0.9, is_exit=True, swing="out"),
        Opening(id="door_meeting", wall_id="wm1", offset=1.0, width=0.9, swing="in"),
    ]
    objects = [place("office.meeting_6", 15.5, 9.0, label="Meeting room")]
    for x in (2.9, 6.7, 10.5):
        for y in (3.5, 7.5):
            objects.append(place("office.bench_4", x, y))
    objects += [place("office.phone_booth", 17.3, 2.0), place("office.phone_booth", 17.3, 3.1)]
    objects += [place("office.locker", 13.5 + 0.9 * k, 0.35) for k in range(3)]
    return Layout(
        space_type="office", rooms=[room], walls=walls, openings=openings, objects=objects,
        constraints=default_constraints("office"),
        key_points=[KeyPoint(id="kp_entrance", name="Entrance", kind="entrance", position=(2.0, 0.6))],
        zones=[
            Zone(id="z_meeting", name="Meeting room", kind="meeting", polygon=rect(13.06, 6.06, 17.9, 11.9),
                 color="#5c6bc0"),
            Zone(id="z_open", name="Open office", kind="office", polygon=rect(0.1, 0.1, 12.94, 11.9), color="#9ccc65"),
        ],
        metadata={"demo": True, "name": "Studio office"},
    )


DEMO_LAYOUTS = {
    "cafe": cafe_layout,
    "event": event_layout,
    "retail": retail_layout,
    "warehouse": warehouse_layout,
    "office": office_layout,
}
