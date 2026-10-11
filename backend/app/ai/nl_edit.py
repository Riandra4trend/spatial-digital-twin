"""Natural-language editing (DT-FR-37).

Sentence → Gemini picks editor functions (function calling) → deterministic executor applies them on a copy of
the layout → preview + diff + new violations → the user confirms by saving. Gemini never chooses sizes: items
come from the library and placement comes from the geometry engine. Without Gemini (no key, private home on the
free tier, quota) a rule-based parser understands common English and Indonesian commands.
"""
from __future__ import annotations

import math
import re
from typing import Any

from shapely.geometry import Point

from ..config import get_settings
from ..geometry.diff import diff_layouts
from ..geometry.evaluate import evaluate_layout
from ..geometry.placement import facing_rotation, place_items
from ..geometry.shapes import polygon_from_coords
from ..library.catalog import LibraryItem, category_props, get_item, items_for
from ..schemas.layout import ConstraintConfig, Layout, LayoutObject, Material, Zone, new_id, normalize_angle
from .gemini import GeminiUnavailable, check_policy, function_calls

MAX_ACTIONS = 8

# ------------------------------------------------------------------------------------------------ schema
def editor_functions(layout: Layout) -> list[dict[str, Any]]:
    lib = [it.id for it in items_for(layout.space_type)] or [it.id for it in items_for(None)]
    return [
        {"name": "add_objects",
         "description": "Add copies of a library item. The engine finds free floor space, keeps doors clear and "
                        "keeps the requested clear aisle between items. Never invent sizes.",
         "parameters": {"type": "object", "properties": {
             "library_id": {"type": "string", "enum": lib},
             "count": {"type": "integer", "minimum": 1, "maximum": 500},
             "aisle_m": {"type": "number", "minimum": 0.3, "maximum": 6,
                         "description": "clear gap between neighbouring items in metres, if the user said one"},
             "arrangement": {"type": "string", "enum": ["auto", "grid", "arc"]},
             "facing": {"type": "string", "description": "what the items face: a key point/object/zone id or name"},
             "zone": {"type": "string", "description": "zone id or name to place the items in"},
         }, "required": ["library_id", "count"]}},
        {"name": "remove_objects",
         "description": "Remove objects, either explicit ids or N items of a category/library item.",
         "parameters": {"type": "object", "properties": {
             "object_ids": {"type": "array", "items": {"type": "string"}},
             "category": {"type": "string"}, "library_id": {"type": "string"},
             "count": {"type": "integer", "minimum": 1, "maximum": 1000},
             "zone": {"type": "string"}}}},
        {"name": "move_objects",
         "description": "Move objects by an offset in metres; +x is right/east on the plan, +y is up/north.",
         "parameters": {"type": "object", "properties": {
             "object_ids": {"type": "array", "items": {"type": "string"}},
             "dx_m": {"type": "number"}, "dy_m": {"type": "number"}}, "required": ["object_ids"]}},
        {"name": "rotate_objects",
         "description": "Rotate objects counter-clockwise by an angle in degrees.",
         "parameters": {"type": "object", "properties": {
             "object_ids": {"type": "array", "items": {"type": "string"}},
             "angle_deg": {"type": "number"}}, "required": ["object_ids", "angle_deg"]}},
        {"name": "face_objects",
         "description": "Turn objects (ids or a whole category) so they face a target such as the stage.",
         "parameters": {"type": "object", "properties": {
             "object_ids": {"type": "array", "items": {"type": "string"}}, "category": {"type": "string"},
             "target": {"type": "string"}}, "required": ["target"]}},
        {"name": "replace_objects",
         "description": "Swap items of one kind for another library item at the same positions.",
         "parameters": {"type": "object", "properties": {
             "from_category": {"type": "string"}, "from_library_id": {"type": "string"},
             "to_library_id": {"type": "string", "enum": lib},
             "count": {"type": "integer", "minimum": 1}}, "required": ["to_library_id"]}},
        {"name": "respace_objects",
         "description": "Re-arrange all items of a kind with a new clear aisle (same count when it fits).",
         "parameters": {"type": "object", "properties": {
             "category": {"type": "string"}, "library_id": {"type": "string"},
             "aisle_m": {"type": "number", "minimum": 0.3, "maximum": 6},
             "facing": {"type": "string"}}, "required": ["aisle_m"]}},
        {"name": "set_constraint",
         "description": "Change a planning rule used by the checks.",
         "parameters": {"type": "object", "properties": {
             "name": {"type": "string", "enum": ["min_aisle", "max_capacity", "door_clearance", "exit_clearance",
                                                 "wheelchair_width", "max_exit_distance"]},
             "value": {"type": "number"}}, "required": ["name", "value"]}},
        {"name": "add_zone",
         "description": "Add a rectangular zone (e.g. queue, stage area) of a size the user stated, near a target.",
         "parameters": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": list(Zone.model_fields["kind"].annotation.__args__)},  # type: ignore[union-attr]
             "name": {"type": "string"}, "near": {"type": "string"},
             "width_m": {"type": "number", "minimum": 0.5, "maximum": 100},
             "depth_m": {"type": "number", "minimum": 0.5, "maximum": 100}}, "required": ["kind", "width_m", "depth_m"]}},
    ]


SYSTEM = (
    "You translate a space planner's request into editor function calls for a floor-plan editor. "
    "Use only the provided functions and only library ids from the enum. Never invent object sizes or positions; "
    "the engine places items. Map 'tables for 10' to the matching round table item, 'aisles'/'apart' to aisle_m. "
    "Refer to existing objects by the ids given in the context. Plan axes: +x right/east, +y up/north."
)


def _context(layout: Layout, selection: list[str]) -> str:
    objs = layout.objects
    lines = [f"space_type: {layout.space_type}", f"objects: {len(objs)}"]
    by_cat: dict[str, int] = {}
    for o in objs:
        by_cat[o.category] = by_cat.get(o.category, 0) + 1
    lines.append("counts: " + ", ".join(f"{k}={v}" for k, v in sorted(by_cat.items())))
    named = [o for o in objs if o.label or not category_props(o.category).seating][:60]
    lines += [f"object {o.id}: {o.label or o.category} ({o.library_id or o.category})" for o in named]
    lines += [f"key_point {k.id}: {k.name} ({k.kind})" for k in layout.key_points]
    lines += [f"zone {z.id}: {z.name} ({z.kind})" for z in layout.zones]
    if selection:
        lines.append("selected: " + ", ".join(selection))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ resolution
def _resolve_target(layout: Layout, ref: str | None) -> tuple[float, float] | None:
    if not ref:
        return None
    r = ref.strip().lower()
    for k in layout.key_points:
        if r in (k.id.lower(), k.name.lower(), k.kind):
            return k.position
    for o in layout.objects:
        if r in (o.id.lower(), (o.label or "").lower(), o.category) or (r in ("stage", "panggung", "pelaminan")
                                                                         and o.category == "stage"):
            return o.position
    for z in layout.zones:
        if r in (z.id.lower(), z.name.lower(), z.kind):
            c = polygon_from_coords(z.polygon).centroid
            return (c.x, c.y)
    for k in layout.key_points:
        if r in k.name.lower() or k.kind in r:
            return k.position
    return None


def _resolve_zone(layout: Layout, ref: str | None):
    if not ref:
        return None
    r = ref.strip().lower()
    for z in layout.zones:
        if r in (z.id.lower(), z.name.lower(), z.kind):
            return polygon_from_coords(z.polygon)
    return None


def _resolve_objects(layout: Layout, refs: list[str] | None, selection: list[str]) -> list[LayoutObject]:
    if not refs:
        return []
    by_id = layout.object_map()
    out: list[LayoutObject] = []
    for ref in refs:
        r = ref.strip().lower()
        if r in ("selected", "selection", "yang dipilih") and selection:
            out += [by_id[i] for i in selection if i in by_id]
            continue
        if ref in by_id:
            out.append(by_id[ref])
            continue
        hits = [o for o in layout.objects if (o.label or "").lower() == r]
        if not hits:
            hits = [o for o in layout.objects if o.category == r or (o.library_id or "") == ref]
        if not hits:
            hits = [o for o in layout.objects if r in (o.label or "").lower()]
        out += hits
    seen, uniq = set(), []
    for o in out:
        if o.id not in seen:
            seen.add(o.id)
            uniq.append(o)
    return uniq


# ------------------------------------------------------------------------------------------------ executor
class ActionError(ValueError):
    pass


def _f(args: dict, key: str, default: float | None = None) -> float | None:
    v = args.get(key, default)
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ActionError(f"{key} must be a number") from None
    if not math.isfinite(v):
        raise ActionError(f"{key} must be finite")
    return v


def apply_action(layout: Layout, name: str, args: dict[str, Any], selection: list[str]) -> tuple[Layout, str]:
    objs = list(layout.objects)
    if name == "add_objects":
        item = get_item(args.get("library_id"))
        if item is None:
            raise ActionError(f"unknown library item {args.get('library_id')}")
        count = int(args.get("count", 1))
        if not 1 <= count <= 500:
            raise ActionError("count must be between 1 and 500")
        gap = _f(args, "aisle_m", layout.constraints.min_aisle) or layout.constraints.min_aisle
        facing = _resolve_target(layout, args.get("facing"))
        if args.get("facing") and facing is None:
            raise ActionError(f"could not find '{args.get('facing')}' to face")
        region = _resolve_zone(layout, args.get("zone"))
        res = place_items(layout, item, count, gap, region=region, facing=facing,
                          arrangement=args.get("arrangement", "auto"))
        if not res.objects:
            raise ActionError("; ".join(res.notes) or "no free space for these items")
        msg = f"added {res.placed} × {item.name} with {gap:.2f} m aisles"
        if facing:
            msg += f" facing {args.get('facing')}"
        if res.notes:
            msg += f" ({'; '.join(res.notes)})"
        return layout.model_copy(update={"objects": objs + res.objects}), msg
    if name == "remove_objects":
        targets = _resolve_objects(layout, args.get("object_ids"), selection)
        if not targets:
            cand = [o for o in objs if (args.get("category") and o.category == args["category"])
                    or (args.get("library_id") and o.library_id == args["library_id"])]
            zone = _resolve_zone(layout, args.get("zone"))
            if zone is not None:
                cand = [o for o in cand if zone.contains(Point(o.position))]
            cand = [o for o in cand if not o.locked]
            n = int(args.get("count") or len(cand))
            # remove the ones farthest from the entrance first (keeps the front of house)
            ent = _resolve_target(layout, "entrance")
            if ent:
                cand.sort(key=lambda o: -math.dist(o.position, ent))
            targets = cand[:n]
        if not targets:
            raise ActionError("nothing matched to remove")
        locked = [o for o in targets if o.locked]
        if locked:
            raise ActionError(f"{len(locked)} matching objects are locked")
        ids = {o.id for o in targets}
        return layout.model_copy(update={"objects": [o for o in objs if o.id not in ids]}), f"removed {len(ids)} objects"
    if name == "move_objects":
        targets = _resolve_objects(layout, args.get("object_ids"), selection)
        if not targets:
            raise ActionError("no objects to move")
        dx, dy = _f(args, "dx_m", 0.0) or 0.0, _f(args, "dy_m", 0.0) or 0.0
        if abs(dx) > 200 or abs(dy) > 200:
            raise ActionError("moves are limited to 200 m")
        ids = {o.id for o in targets if not o.locked}
        new = [o.model_copy(update={"position": (o.position[0] + dx, o.position[1] + dy)}) if o.id in ids else o
               for o in objs]
        return layout.model_copy(update={"objects": new}), f"moved {len(ids)} objects by ({dx:+.2f}, {dy:+.2f}) m"
    if name == "rotate_objects":
        targets = _resolve_objects(layout, args.get("object_ids"), selection)
        if not targets:
            raise ActionError("no objects to rotate")
        ang = math.radians(_f(args, "angle_deg", 0.0) or 0.0)
        ids = {o.id for o in targets if not o.locked}
        new = [o.model_copy(update={"rotation": normalize_angle(o.rotation + ang)}) if o.id in ids else o for o in objs]
        return layout.model_copy(update={"objects": new}), f"rotated {len(ids)} objects by {math.degrees(ang):.0f}°"
    if name == "face_objects":
        target = _resolve_target(layout, args.get("target"))
        if target is None:
            raise ActionError(f"could not find '{args.get('target')}'")
        targets = _resolve_objects(layout, args.get("object_ids"), selection)
        if not targets and args.get("category"):
            targets = [o for o in objs if o.category == args["category"]]
        ids = {o.id for o in targets if not o.locked}
        if not ids:
            raise ActionError("no objects to turn")
        new = [o.model_copy(update={"rotation": normalize_angle(facing_rotation(o.position, target))}) if o.id in ids
               else o for o in objs]
        return layout.model_copy(update={"objects": new}), f"turned {len(ids)} objects to face {args.get('target')}"
    if name == "replace_objects":
        to = get_item(args.get("to_library_id"))
        if to is None:
            raise ActionError(f"unknown library item {args.get('to_library_id')}")
        cand = [o for o in objs if not o.locked and ((args.get("from_library_id") and o.library_id == args["from_library_id"])
                                                     or (args.get("from_category") and o.category == args["from_category"]))]
        if not cand:
            raise ActionError("nothing matched to replace")
        cand = cand[: int(args.get("count") or len(cand))]
        ids = {o.id for o in cand}
        new = [o.model_copy(update={"library_id": to.id, "category": to.category, "size": to.size, "shape": to.shape,
                                    "seats": to.seats, "material": Material(color=to.color)}) if o.id in ids else o
               for o in objs]
        return layout.model_copy(update={"objects": new}), f"replaced {len(ids)} objects with {to.name}"
    if name == "respace_objects":
        gap = _f(args, "aisle_m")
        group = [o for o in objs if not o.locked and ((args.get("library_id") and o.library_id == args["library_id"])
                                                      or (args.get("category") and o.category == args["category"]))]
        if not group or gap is None:
            raise ActionError("nothing matched to re-space")
        item = get_item(group[0].library_id)
        if item is None:
            raise ActionError("re-spacing needs library items")
        ids = {o.id for o in group}
        base = layout.model_copy(update={"objects": [o for o in objs if o.id not in ids]})
        facing = _resolve_target(layout, args.get("facing"))
        res = place_items(base, item, len(group), gap, facing=facing)
        if not res.objects:
            raise ActionError("no free space with that aisle width")
        msg = f"re-arranged {res.placed} × {item.name} with {gap:.2f} m aisles"
        if res.placed < len(group):
            msg += f" (only {res.placed} of {len(group)} fit)"
        return base.model_copy(update={"objects": list(base.objects) + res.objects}), msg
    if name == "set_constraint":
        key, value = args.get("name"), _f(args, "value")
        if key not in ConstraintConfig.model_fields or value is None:
            raise ActionError("unknown rule")
        data = layout.constraints.model_dump()
        data[key] = int(value) if key == "max_capacity" else value
        try:
            cfg = ConstraintConfig.model_validate(data)
        except ValueError as e:
            raise ActionError(str(e)) from None
        return layout.model_copy(update={"constraints": cfg}), f"set {key} to {value:g}"
    if name == "add_zone":
        w, d = _f(args, "width_m"), _f(args, "depth_m")
        if not w or not d:
            raise ActionError("zone width and depth are required")
        near = _resolve_target(layout, args.get("near"))
        if near is None:
            from ..geometry.shapes import plan_geometry

            c = plan_geometry(layout).floor.centroid
            near = (c.x, c.y)
        x, y = near
        zone = Zone(id=new_id("zone"), name=args.get("name") or str(args.get("kind", "zone")).title(),
                    kind=args.get("kind", "other"),
                    polygon=[(x - w / 2, y - d / 2), (x + w / 2, y - d / 2), (x + w / 2, y + d / 2), (x - w / 2, y + d / 2)])
        return layout.model_copy(update={"zones": [*layout.zones, zone]}), f"added zone {zone.name} ({w:g}×{d:g} m)"
    raise ActionError(f"unknown function {name}")


# ------------------------------------------------------------------------------------------------ rules parser
_NUM = r"(\d+(?:[.,]\d+)?)"
_WORDS = {
    "table": ["table", "tables", "meja"], "chair": ["chair", "chairs", "kursi", "seat", "seats"],
    "sofa": ["sofa", "sofas", "couch"], "counter": ["counter", "bar", "kasir", "cashier"],
    "shelf": ["shelf", "shelves", "gondola", "rak"], "rack": ["rack", "racks", "rak palet"],
    "stage": ["stage", "panggung", "pelaminan"], "stool": ["stool", "stools"], "desk": ["desk", "desks"],
    "plant": ["plant", "plants", "tanaman", "planter"], "booth": ["booth", "booths"], "fridge": ["fridge", "kulkas"],
    "floor_finish": ["dance floor", "lantai dansa", "runner"], "screen": ["screen", "layar"],
}
_DIRS = {"left": (-1, 0), "kiri": (-1, 0), "west": (-1, 0), "barat": (-1, 0), "right": (1, 0), "kanan": (1, 0),
         "east": (1, 0), "timur": (1, 0), "up": (0, 1), "atas": (0, 1), "north": (0, 1), "utara": (0, 1),
         "down": (0, -1), "bawah": (0, -1), "south": (0, -1), "selatan": (0, -1)}


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _category_of(phrase: str) -> str | None:
    p = phrase.lower()
    best = None
    for cat, words in _WORDS.items():
        for w in words:
            if re.search(rf"\b{re.escape(w)}\b", p) and (best is None or len(w) > best[1]):
                best = (cat, len(w))
    return best[0] if best else None


def match_library(phrase: str, space_type: str) -> LibraryItem | None:
    p = phrase.lower()
    cat = _category_of(p)
    seats = None
    m = re.search(r"(?:for|untuk|of)\s+(\d+)", p) or re.search(r"(\d+)\s*(?:seats?|orang|pax|guests?|people|kursi)", p)
    if m:
        seats = int(m.group(1))
    cands = [it for it in items_for(space_type) if cat is None or it.category == cat] or \
            [it for it in items_for(None) if cat is None or it.category == cat]
    if not cands:
        return None

    def score(it: LibraryItem) -> float:
        s = 0.0
        name = it.name.lower()
        s += sum(1.0 for tok in re.findall(r"[a-z]+", p) if len(tok) > 2 and tok in name)
        if seats is not None:
            s += 3.0 if it.seats == seats else (-1.0 if it.seats else -0.5)
        if any(w in p for w in ("round", "bundar", "bulat")):
            s += 1.5 if it.shape == "round" else -1.0
        if any(w in p for w in ("square", "kotak", "persegi")):
            s += 1.0 if it.shape == "box" else -1.0
        if "banquet" in p or "panjang" in p or "long" in p:
            s += 1.5 if "banquet" in it.id else 0.0
        if space_type in it.space_types:
            s += 0.5
        if it.category == "table" and seats is None and it.seats > 0:
            s += 0.3  # prefer full sets for plain "tables"
        return s

    return max(cands, key=score)


def parse_rules(text: str, layout: Layout, selection: list[str]) -> list[tuple[str, dict[str, Any]]]:
    t = text.strip().lower()
    t = re.sub(r"\s+", " ", t)
    actions: list[tuple[str, dict[str, Any]]] = []
    for clause in re.split(r"\s*(?:;|\band then\b|\blalu\b|\bkemudian\b)\s*", t):
        if not clause:
            continue
        m = re.match(rf"^(?:please |tolong )?(add|place|put|insert|tambah(?:kan)?|taruh|pasang)\s+(\d+)\s+(.+)$", clause)
        if m:
            count, rest = int(m.group(2)), m.group(3)
            facing = None
            fm = re.search(r"(?:facing|menghadap(?: ke)?|towards|toward)\s+(?:the\s+)?([a-z0-9_ ]+?)(?:\s+(?:with|dengan|,)|$)",
                           rest)
            if fm:
                facing = fm.group(1).strip()
            gap = None
            gm = re.search(rf"{_NUM}\s*m(?:eter)?s?\s*(?:aisles?|apart|gaps?|spacing|lorong|jarak)", rest) or \
                re.search(rf"(?:aisles?|jarak|lorong|spacing|gap)\s*(?:of\s*)?{_NUM}\s*m", rest)
            if gm:
                gap = _num(gm.group(1))
            item_phrase = re.split(r"\b(?:facing|menghadap|with|dengan|in the|di)\b", rest)[0]
            item = match_library(item_phrase if _category_of(item_phrase) else rest, layout.space_type)
            if item is None:
                raise ActionError(f"no library item matches '{item_phrase.strip()}'")
            args: dict[str, Any] = {"library_id": item.id, "count": count}
            if gap is not None:
                args["aisle_m"] = gap
            if facing:
                args["facing"] = facing
            zm = re.search(r"\b(?:in|di)\s+(?:the\s+)?([a-z0-9_ ]+?)\s+(?:zone|area|zona)\b", rest)
            if zm:
                args["zone"] = zm.group(1)
            actions.append(("add_objects", args))
            continue
        m = re.match(rf"^(?:please |tolong )?(remove|delete|hapus|buang|kurangi)\s+(?:(\d+)\s+)?(?:the\s+)?(.+)$", clause)
        if m:
            phrase = m.group(3)
            if phrase.strip() in ("selected", "selection", "yang dipilih"):
                actions.append(("remove_objects", {"object_ids": ["selected"]}))
                continue
            item = match_library(phrase, layout.space_type) if re.search(r"for|untuk|round|bundar", phrase) else None
            args = {"count": int(m.group(2))} if m.group(2) else {}
            if item is not None and any(o.library_id == item.id for o in layout.objects):
                args["library_id"] = item.id
            else:
                cat = _category_of(phrase)
                if cat is None:
                    raise ActionError(f"don't know what '{phrase}' refers to")
                args["category"] = cat
            actions.append(("remove_objects", args))
            continue
        m = re.match(rf"^(?:move|geser|pindah(?:kan)?)\s+(?:the\s+)?(.+?)\s+{_NUM}\s*(?:m|meter|metres|meters)\s+(?:to the\s+|ke\s+)?(\w+)$", clause)
        if m:
            ref, dist, d = m.group(1), _num(m.group(2)), m.group(3)
            if d not in _DIRS:
                raise ActionError(f"unknown direction '{d}'")
            ux, uy = _DIRS[d]
            refs = ["selected"] if ref in ("selected", "selection", "it", "yang dipilih") else [ref]
            if refs != ["selected"] and not _resolve_objects(layout, refs, selection):
                cat = _category_of(ref)
                refs = [o.id for o in layout.objects if o.category == cat] if cat else refs
            actions.append(("move_objects", {"object_ids": refs, "dx_m": ux * dist, "dy_m": uy * dist}))
            continue
        m = re.match(rf"^(?:rotate|putar)\s+(?:the\s+)?(.+?)\s+(?:by\s+)?(-?\d+(?:\.\d+)?)\s*(?:deg|degrees|°|derajat)?$", clause)
        if m:
            ref = m.group(1)
            refs = ["selected"] if ref in ("selected", "selection", "it", "yang dipilih") else [ref]
            actions.append(("rotate_objects", {"object_ids": refs, "angle_deg": _num(m.group(2))}))
            continue
        m = re.match(r"^(?:make|turn|arahkan|hadapkan)\s+(?:all\s+|semua\s+)?(?:the\s+)?(.+?)\s+(?:face|facing|menghadap(?: ke)?)\s+(?:the\s+)?(.+)$", clause)
        if m:
            cat = _category_of(m.group(1))
            args = {"target": m.group(2)}
            if m.group(1) in ("selected", "yang dipilih"):
                args["object_ids"] = ["selected"]
            elif cat:
                args["category"] = cat
            actions.append(("face_objects", args))
            continue
        m = re.match(r"^(?:replace|swap|ganti)\s+(?:all\s+|semua\s+)?(?:the\s+)?(.+?)\s+(?:with|by|dengan)\s+(.+)$", clause)
        if m:
            src_phrase, dst = m.group(1), match_library(m.group(2), layout.space_type)
            if dst is None:
                raise ActionError(f"no library item matches '{m.group(2)}'")
            src_item = match_library(src_phrase, layout.space_type)
            args = {"to_library_id": dst.id}
            if src_item is not None and any(o.library_id == src_item.id for o in layout.objects):
                args["from_library_id"] = src_item.id
            else:
                args["from_category"] = _category_of(src_phrase) or ""
            actions.append(("replace_objects", args))
            continue
        m = re.match(rf"^(?:set|ubah|atur)\s+(?:the\s+)?(max(?:imum)?\s+capacity|kapasitas\s+maks(?:imal|imum)?|min(?:imum)?\s+aisle|lebar\s+lorong)\s+(?:to|ke|=|menjadi)?\s*{_NUM}", clause)
        if m:
            key = "max_capacity" if "cap" in m.group(1) or "kapasitas" in m.group(1) else "min_aisle"
            actions.append(("set_constraint", {"name": key, "value": _num(m.group(2))}))
            continue
        m = re.match(rf"^(?:space|respace|spread|atur jarak)\s+(?:the\s+|all\s+)?(.+?)\s+{_NUM}\s*m(?:eter)?\s*(?:apart)?$", clause)
        if m:
            cat = _category_of(m.group(1))
            if cat is None:
                raise ActionError(f"don't know what '{m.group(1)}' refers to")
            actions.append(("respace_objects", {"category": cat, "aisle_m": _num(m.group(2))}))
            continue
        raise ActionError(f"could not understand '{clause}'")
    return actions


# ------------------------------------------------------------------------------------------------ entry point
def plan_and_apply(layout: Layout, text: str, *, selection: list[str] | None = None,
                   allow_cloud: bool = True) -> dict[str, Any]:
    selection = selection or []
    engine, interpretation, warnings = "rules", "", []
    actions: list[tuple[str, dict[str, Any]]] = []
    s = get_settings()
    if s.gemini_api_key:
        try:
            check_policy(private_home=not allow_cloud)
            prompt = f"Layout context:\n{_context(layout, selection)}\n\nRequest: {text}"
            actions, interpretation = function_calls(s.gemini_model_flash, prompt, editor_functions(layout), system=SYSTEM)
            engine = "gemini"
            if not actions:
                warnings.append("Gemini did not choose any edit; trying the built-in parser")
        except GeminiUnavailable as e:
            warnings.append(f"{e}; used the built-in parser")
    if not actions:
        engine = "rules"
        try:
            actions = parse_rules(text, layout, selection)
        except ActionError as e:
            return {"ok": False, "engine": engine, "error": str(e), "actions": [], "warnings": warnings,
                    "hint": "Try e.g. 'add 12 round tables for 10 facing the stage with 1.5 m aisles', "
                            "'remove 2 tables', 'move the counter 1 m left', 'tambah 6 meja'."}
    actions = actions[:MAX_ACTIONS]
    before = evaluate_layout(layout, with_sightlines=False, with_egress=False)
    current = layout
    results = []
    for name, args in actions:
        try:
            current, msg = apply_action(current, name, args, selection)
            results.append({"function": name, "args": args, "ok": True, "message": msg})
        except ActionError as e:
            results.append({"function": name, "args": args, "ok": False, "message": str(e)})
    after = evaluate_layout(current, with_sightlines=False, with_egress=False)
    old_ids = {v["id"] for v in before["violations"]}
    new_violations = [v for v in after["violations"] if v["id"] not in old_ids]
    cap0, cap1 = before["metrics"]["capacity"]["total"], after["metrics"]["capacity"]["total"]
    done = [r["message"] for r in results if r["ok"]]
    failed = [r["message"] for r in results if not r["ok"]]
    explanation = "; ".join(done) if done else "No change was made"
    explanation += f". Capacity {cap0} → {cap1}."
    if new_violations:
        explanation += f" {len(new_violations)} new issue(s) to review."
    if failed:
        explanation += " Not applied: " + "; ".join(failed) + "."
    return {
        "ok": bool(done), "engine": engine, "interpretation": interpretation, "actions": results,
        "layout": current.model_dump(mode="json"), "diff": diff_layouts(layout, current),
        "new_violations": new_violations[:100], "capacity": {"before": cap0, "after": cap1},
        "explanation": explanation, "warnings": warnings,
    }

