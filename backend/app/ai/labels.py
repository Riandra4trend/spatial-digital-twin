"""Label suggestions for scanned items the detector could not match (stay as movable scanned blocks).

Gemini (lite) sees only crops in which people are already masked; the size-based heuristic is the fallback.
Suggestions are shown in the review step and never applied without the reviewer.
"""
from __future__ import annotations

from typing import Any

from ..config import get_settings
from ..library.catalog import CATEGORY_PROPS
from .gemini import GeminiUnavailable, check_policy, generate_json, image_part

CATEGORIES = sorted(k for k in CATEGORY_PROPS if k not in ("scan_block",))
SCHEMA = {"type": "object", "properties": {
    "category": {"type": "string", "enum": CATEGORIES},
    "label": {"type": "string"},
    "confidence": {"type": "number"}}, "required": ["category", "label", "confidence"]}


def heuristic_label(size: tuple[float, float, float]) -> dict[str, Any]:
    w, d, h = sorted(size[:2], reverse=True) + [size[2]]
    area = w * d
    if h < 0.12 and area > 2:
        return {"category": "floor_finish", "label": "Floor covering", "confidence": 0.4}
    if 0.65 <= h <= 0.8 and 0.35 <= area <= 4.5:
        return {"category": "table", "label": "Table", "confidence": 0.45}
    if 0.75 <= h <= 1.05 and w <= 0.65 and d <= 0.65:
        return {"category": "chair", "label": "Chair", "confidence": 0.4}
    if 0.6 <= h <= 0.95 and 1.2 <= w <= 3.2 and 0.7 <= d <= 1.1:
        return {"category": "sofa", "label": "Sofa", "confidence": 0.35}
    if 0.85 <= h <= 1.2 and w >= 1.0 and d <= 1.0:
        return {"category": "counter", "label": "Counter", "confidence": 0.35}
    if h >= 1.4 and d <= 0.7 and w >= 0.8:
        return {"category": "shelf", "label": "Shelf", "confidence": 0.35}
    if h >= 2.5 and d >= 0.8:
        return {"category": "rack", "label": "Rack", "confidence": 0.3}
    if 1.6 <= h <= 2.2 and w <= 1.3 and d <= 0.9:
        return {"category": "fridge", "label": "Fridge / tall unit", "confidence": 0.3}
    if h <= 0.8 and area >= 6:
        return {"category": "stage", "label": "Platform", "confidence": 0.3}
    return {"category": "other", "label": "Unknown item", "confidence": 0.2}


def suggest_label(crop_png: bytes | None, size: tuple[float, float, float], *, private_home: bool,
                  people_masked: bool) -> dict[str, Any]:
    base = {**heuristic_label(size), "engine": "heuristic"}
    s = get_settings()
    if crop_png is None or not s.gemini_api_key:
        return base
    try:
        check_policy(private_home=private_home, imagery=True, people_masked=people_masked)
        w, d, h = size
        raw = generate_json(s.gemini_model_lite, [image_part(crop_png), (
            f"What furniture or fixture is this (measured {w:.2f} × {d:.2f} × {h:.2f} m)? Choose the closest "
            "category and a short label.")], SCHEMA)
        if raw.get("category") in CATEGORIES:
            return {"category": raw["category"], "label": str(raw.get("label", ""))[:80] or raw["category"],
                    "confidence": max(0.0, min(1.0, float(raw.get("confidence", 0.5)))), "engine": "gemini"}
    except (GeminiUnavailable, ValueError, TypeError):
        pass
    return base
