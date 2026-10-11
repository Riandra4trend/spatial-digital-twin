"""Small helpers shared by every exporter: colours, display names, levels and number formatting."""
from __future__ import annotations

import math
import numbers
from functools import lru_cache

from PIL import ImageColor

from ..library.catalog import get_item
from ..schemas.layout import Layout, LayoutObject, Zone

RGB = tuple[float, float, float]

DEFAULT_OBJECT_COLOR = "#b9a68f"
GLASS_COLOR = "#a9d3e8"
RAILING_COLOR = "#6b6f73"
STAIR_COLOR = "#bdb5a6"
COLUMN_COLOR = "#8f8a83"

# Fallback colours for objects without a library item or material colour.
CATEGORY_COLORS: dict[str, str] = {
    "table": "#b9a68f", "chair": "#7a5c43", "stool": "#3d3a36", "bench": "#8d6e63", "sofa": "#5a6b7a",
    "booth": "#8a4b3c", "counter": "#6b5444", "checkout": "#5b6770", "shelf": "#e8e6e1", "rack": "#e07b39",
    "pallet": "#c8a165", "stage": "#3e2723", "screen": "#fafafa", "floor_finish": "#a1887f", "fridge": "#dfe6ea",
    "display": "#c9d6df", "desk": "#d7ccc8", "cabinet": "#eceff1", "plant": "#4caf50", "bin": "#616161",
    "machine": "#607d8b", "barrier": "#333333", "decor": "#d7ccc8", "booth_pod": "#455a64",
    "scan_block": "#b0bec5", "other": "#b0bec5",
}

# Default zone colours per kind (used when a zone has no explicit colour).
ZONE_KIND_COLORS: dict[str, str] = {
    "seating": "#7cb342", "queue": "#fb8c00", "service": "#8e24aa", "kitchen": "#8d6e63", "stage": "#3949ab",
    "dance_floor": "#3949ab", "entrance": "#42a5f5", "checkout": "#ef5350", "storage": "#78909c",
    "picking": "#ffb300", "packing": "#5e35b1", "office": "#9ccc65", "meeting": "#5c6bc0",
    "circulation": "#9e9e9e", "standing": "#26c6da", "no_go": "#e53935", "display": "#26a69a",
    "waiting": "#ffca28", "other": "#90a4ae",
}


@lru_cache(maxsize=2048)
def parse_color(value: str | None, default: str = "#999999") -> RGB:
    """Parse any CSS colour (``#rgb``, ``#rrggbb``, ``#rrggbbaa``, ``rgb()``, names) into 0-1 floats."""
    for candidate in (value, default, "#999999"):
        if not candidate or not isinstance(candidate, str):
            continue
        try:
            rgb = ImageColor.getrgb(candidate.strip())
        except (ValueError, AttributeError):
            continue
        return (rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    return (0.6, 0.6, 0.6)


def to_hex(rgb: RGB) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02x}" for c in rgb)


def mix(a: RGB, b: RGB, t: float) -> RGB:
    """Linear blend: ``t = 0`` gives ``a``, ``t = 1`` gives ``b``."""
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def darken(rgb: RGB, amount: float = 0.35) -> RGB:
    return mix(rgb, (0.0, 0.0, 0.0), amount)


def luminance(rgb: RGB) -> float:
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def object_color(o: LayoutObject) -> RGB:
    """Display colour of an object: material colour, else library colour, else a category default."""
    if o.material is not None and o.material.color:
        return parse_color(o.material.color, DEFAULT_OBJECT_COLOR)
    item = get_item(o.library_id)
    if item is not None:
        return parse_color(item.color, DEFAULT_OBJECT_COLOR)
    if o.scan_block is not None and o.scan_block.color:
        return parse_color(o.scan_block.color, DEFAULT_OBJECT_COLOR)
    return parse_color(CATEGORY_COLORS.get(o.category), DEFAULT_OBJECT_COLOR)


def zone_color(z: Zone) -> RGB:
    return parse_color(z.color, ZONE_KIND_COLORS.get(z.kind, ZONE_KIND_COLORS["other"]))


def humanize(text: str) -> str:
    text = text.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else text


def object_type_name(o: LayoutObject) -> str:
    """Name of the object's type (library item name, else the category)."""
    item = get_item(o.library_id)
    if item is not None:
        return item.name
    if o.scan_block is not None and o.scan_block.suggested_label:
        return o.scan_block.suggested_label
    return humanize(o.category)


def object_display_name(o: LayoutObject) -> str:
    """What a person calls this object: its label, else its type name."""
    return (o.label or "").strip() or object_type_name(o)


def layout_name(layout: Layout, fallback: str = "Layout") -> str:
    name = layout.metadata.get("name") if isinstance(layout.metadata, dict) else None
    return str(name).strip() if name else fallback


def level_elevation(layout: Layout, level_id: str) -> float:
    try:
        return float(layout.level(level_id).elevation)
    except KeyError:
        return 0.0


def level_height(layout: Layout, level_id: str) -> float:
    try:
        return float(layout.level(level_id).height)
    except KeyError:
        return 3.0


def levels_with_content(layout: Layout) -> list[str]:
    """Level ids that carry at least one element (always at least the first level)."""
    used: set[str] = set()
    for coll in (layout.rooms, layout.walls, layout.columns, layout.stairs, layout.zones, layout.key_points,
                 layout.objects):
        used.update(el.level for el in coll)
    ids = [lv.id for lv in layout.levels if lv.id in used]
    return ids or [layout.levels[0].id]


def fmt_m(value: float, decimals: int = 2) -> str:
    """Metres with fixed decimals (``14.00``)."""
    if not math.isfinite(value):
        return "-"
    return f"{value:.{decimals}f}"


def fmt_num(value: float | int | None, decimals: int = 1) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, numbers.Integral):
        return f"{int(value):,}"
    value = float(value)
    if not math.isfinite(value):
        return "-"
    if abs(value - round(value)) < 1e-9 and abs(value) >= 100:
        return f"{int(round(value)):,}"
    return f"{value:,.{decimals}f}"
