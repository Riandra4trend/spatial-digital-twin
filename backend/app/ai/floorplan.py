"""Gemini proposes walls, doors and windows from a floor-plan image (DT-FR-07).

Output is in image pixel coordinates; metres come from the user's reference line (or a scale the user
confirms). Floor-plan images contain no personal data, but private-home spaces still stay off the free tier.
"""
from __future__ import annotations

from typing import Any

from ..config import get_settings
from .gemini import GeminiUnavailable, check_policy, generate_json, image_part

_PT = {"type": "number"}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "walls": {"type": "array", "items": {"type": "object", "properties": {
            "x1": _PT, "y1": _PT, "x2": _PT, "y2": _PT, "thickness_px": _PT,
            "kind": {"type": "string", "enum": ["exterior", "interior", "glass"]}},
            "required": ["x1", "y1", "x2", "y2"]}},
        "doors": {"type": "array", "items": {"type": "object", "properties": {
            "x": _PT, "y": _PT, "width_px": _PT}, "required": ["x", "y", "width_px"]}},
        "windows": {"type": "array", "items": {"type": "object", "properties": {
            "x": _PT, "y": _PT, "width_px": _PT}, "required": ["x", "y", "width_px"]}},
        "rooms": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "x": _PT, "y": _PT}, "required": ["name", "x", "y"]}},
        "scale_hint": {"type": "object", "properties": {
            "x1": _PT, "y1": _PT, "x2": _PT, "y2": _PT, "meters": _PT, "label": {"type": "string"}}},
    },
    "required": ["walls"],
}

PROMPT = (
    "This is an architectural floor plan image of {w}×{h} pixels (origin top-left, x right, y down). "
    "List every wall as a straight centre-line segment in pixel coordinates with its drawn thickness, every door "
    "and window opening (centre point and width in pixels) and room labels you can read. If a dimension line with "
    "a written length is visible, return its two end points and the length converted to metres in scale_hint. "
    "Do not guess dimensions that are not written on the drawing."
)


def _clamp(v: Any, hi: float) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(hi, f))


def validate_proposal(raw: dict[str, Any], w: int, h: int) -> dict[str, Any]:
    out: dict[str, Any] = {"walls": [], "doors": [], "windows": [], "rooms": [], "scale_hint": None}
    for wl in raw.get("walls", [])[:2000]:
        pts = [_clamp(wl.get(k), w if k.startswith("x") else h) for k in ("x1", "y1", "x2", "y2")]
        if None in pts:
            continue
        x1, y1, x2, y2 = pts  # type: ignore[misc]
        if (x2 - x1) ** 2 + (y2 - y1) ** 2 < 25:
            continue
        t = _clamp(wl.get("thickness_px", 6), 200) or 6.0
        out["walls"].append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "thickness_px": t,
                             "kind": wl.get("kind", "interior") if wl.get("kind") in ("exterior", "interior", "glass")
                             else "interior"})
    for key in ("doors", "windows"):
        for d in raw.get(key, [])[:1000]:
            x, y, wd = _clamp(d.get("x"), w), _clamp(d.get("y"), h), _clamp(d.get("width_px"), max(w, h))
            if None not in (x, y, wd) and wd > 2:
                out[key].append({"x": x, "y": y, "width_px": wd})
    for r in raw.get("rooms", [])[:500]:
        x, y = _clamp(r.get("x"), w), _clamp(r.get("y"), h)
        if x is not None and y is not None and isinstance(r.get("name"), str):
            out["rooms"].append({"name": r["name"][:100], "x": x, "y": y})
    sh = raw.get("scale_hint") or {}
    if all(k in sh for k in ("x1", "y1", "x2", "y2", "meters")):
        pts = [_clamp(sh[k], w if k.startswith("x") else h) for k in ("x1", "y1", "x2", "y2")]
        m = _clamp(sh["meters"], 10000)
        if None not in pts and m and m > 0:
            out["scale_hint"] = {"x1": pts[0], "y1": pts[1], "x2": pts[2], "y2": pts[3], "meters": m,
                                 "label": str(sh.get("label", ""))[:100], "needs_confirmation": True}
    return out


def propose_from_image(png: bytes, width: int, height: int, *, private_home: bool) -> dict[str, Any]:
    s = get_settings()
    if not s.gemini_api_key:
        raise GeminiUnavailable("Gemini is not configured")
    check_policy(private_home=private_home)
    raw = generate_json(s.gemini_model_flash, [image_part(png), PROMPT.format(w=width, h=height)], SCHEMA)
    if not isinstance(raw, dict):
        raise GeminiUnavailable("unexpected floor-plan answer")
    return validate_proposal(raw, width, height)
