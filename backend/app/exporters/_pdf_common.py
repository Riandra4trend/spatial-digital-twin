"""Helpers shared by the plan PDF and the option report: paper sizes, metric formatting, page numbering."""
from __future__ import annotations

import math
import numbers
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen import canvas as rl_canvas

from ._common import fmt_num, humanize
from .fonts import pdf_font_names, safe_text

MM = 72.0 / 25.4

PAPER_MM: dict[str, tuple[float, float]] = {
    "A0": (841.0, 1189.0), "A1": (594.0, 841.0), "A2": (420.0, 594.0), "A3": (297.0, 420.0), "A4": (210.0, 297.0),
    "A5": (148.0, 210.0), "LETTER": (215.9, 279.4), "LEGAL": (215.9, 355.6), "TABLOID": (279.4, 431.8),
    "ANSI_B": (279.4, 431.8), "ANSI_C": (431.8, 558.8), "ANSI_D": (558.8, 863.6),
}

INK = colors.HexColor("#222222")
MUTED = colors.HexColor("#6b6b6b")
RULE = colors.HexColor("#b8b8b8")
ACCENT = colors.HexColor("#1f5f8b")
GOOD = colors.HexColor("#2e7d32")
BAD = colors.HexColor("#c62828")
WARN = colors.HexColor("#ef6c00")
SHADE = colors.HexColor("#f2f1ee")


def paper_size(paper: str, orientation: str) -> tuple[float, float]:
    """Page size in points for a named paper and ``landscape`` / ``portrait`` orientation."""
    key = (paper or "A3").strip().upper().replace(" ", "_")
    if key not in PAPER_MM:
        raise ValueError(f"unknown paper size '{paper}' (expected one of {', '.join(sorted(PAPER_MM))})")
    orient = (orientation or "landscape").strip().lower()
    if orient not in ("landscape", "portrait"):
        raise ValueError("orientation must be 'landscape' or 'portrait'")
    w, h = PAPER_MM[key]
    if orient == "landscape":
        w, h = max(w, h), min(w, h)
    else:
        w, h = min(w, h), max(w, h)
    return w * MM, h * MM


def esc(text: Any, bold: bool = False) -> str:
    """Text safe for a reportlab Paragraph (XML-escaped, glyphs supported by the font)."""
    return escape(safe_text("" if text is None else text, bold))


@lru_cache(maxsize=1)
def styles() -> dict[str, ParagraphStyle]:
    regular, bold = pdf_font_names()
    base = ParagraphStyle("base", fontName=regular, fontSize=8.5, leading=11, textColor=INK)
    return {
        "base": base,
        "small": ParagraphStyle("small", parent=base, fontSize=7, leading=8.6),
        "tiny": ParagraphStyle("tiny", parent=base, fontSize=6, leading=7.2, textColor=MUTED),
        "muted": ParagraphStyle("muted", parent=base, textColor=MUTED),
        "cell": ParagraphStyle("cell", parent=base, fontSize=7.2, leading=8.8),
        "cell_bold": ParagraphStyle("cell_bold", parent=base, fontName=bold, fontSize=7.2, leading=8.8),
        "h1": ParagraphStyle("h1", parent=base, fontName=bold, fontSize=20, leading=24, spaceAfter=6),
        "h2": ParagraphStyle("h2", parent=base, fontName=bold, fontSize=13.5, leading=17, spaceBefore=4,
                             spaceAfter=6, textColor=ACCENT),
        "h3": ParagraphStyle("h3", parent=base, fontName=bold, fontSize=10, leading=13, spaceBefore=6, spaceAfter=3),
        "body": ParagraphStyle("body", parent=base, fontSize=9.5, leading=13.5, spaceAfter=5),
        "bullet": ParagraphStyle("bullet", parent=base, fontSize=9.5, leading=13.5, leftIndent=12, bulletIndent=2,
                                 spaceAfter=2),
        "panel_h": ParagraphStyle("panel_h", parent=base, fontName=bold, fontSize=8, leading=10, spaceBefore=2,
                                  spaceAfter=2, textColor=ACCENT),
    }


# --------------------------------------------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------------------------------------------


def _num(v: Any) -> float | None:
    """A finite real number (numpy scalars included) as float, else ``None``."""
    if isinstance(v, bool) or v is None or not isinstance(v, numbers.Real):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def capacity_total(m: Mapping[str, Any]) -> float | None:
    cap = m.get("capacity")
    if isinstance(cap, Mapping):
        return _num(cap.get("total", cap.get("seats")))
    return _num(cap)


def violation_counts(m: Mapping[str, Any], violations: Iterable[Mapping[str, Any]] | None = None) -> tuple[int, int, int]:
    """(total, errors, warnings) from the metrics summary, else from the violation list."""
    v = m.get("violations")
    if isinstance(v, Mapping):
        return int(v.get("total") or 0), int(v.get("errors") or 0), int(v.get("warnings") or 0)
    if _num(v) is not None and violations is None:
        return int(v), 0, 0
    items = list(violations or [])
    if items:
        errors = sum(1 for x in items if x.get("severity") == "error")
        warnings = sum(1 for x in items if x.get("severity") == "warning")
        return len(items), errors, warnings
    if _num(v) is not None:
        return int(v), 0, 0
    return 0, 0, 0


def egress_seconds(m: Mapping[str, Any]) -> float | None:
    e = m.get("egress")
    if isinstance(e, Mapping):
        return _num(e.get("evacuation_s"))
    if isinstance(e, list):
        vals = [_num(x.get("evacuation_s")) for x in e if isinstance(x, Mapping)]
        vals = [x for x in vals if x is not None]
        return max(vals) if vals else None
    return _num(m.get("egress_s"))


def routes(m: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    r = m.get("routes")
    return [x for x in r if isinstance(x, Mapping)] if isinstance(r, list) else []


def sightlines(m: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    s = m.get("sightlines")
    return [x for x in s if isinstance(x, Mapping)] if isinstance(s, list) else []


_HANDLED = {
    "capacity", "code_capacity", "floor_area_m2", "occupied_area_m2", "free_area_m2", "circulation_area_m2",
    "m2_per_seat", "counts", "routes", "sightlines", "accessibility", "egress", "violations", "levels",
}


def metric_rows(m: Mapping[str, Any] | None, *, full: bool = True,
                violations: Iterable[Mapping[str, Any]] | None = None) -> list[tuple[str, str]]:
    """Human-readable (label, value) rows for a metrics dict (``evaluate_layout`` format or a flat dict)."""
    if not m:
        return []
    rows: list[tuple[str, str]] = []
    cap = m.get("capacity")
    if isinstance(cap, Mapping):
        total, seats, standing = cap.get("total"), cap.get("seats"), cap.get("standing")
        detail = []
        if seats is not None:
            detail.append(f"{fmt_num(seats)} seated")
        if standing:
            detail.append(f"{fmt_num(standing)} standing")
        rows.append(("Capacity", f"{fmt_num(total if total is not None else seats)} persons"
                                 + (f" ({', '.join(detail)})" if detail else "")))
    elif _num(cap) is not None:
        rows.append(("Capacity", f"{fmt_num(cap)} persons"))
    if _num(m.get("code_capacity")) is not None:
        rows.append(("Occupant-load limit", f"{fmt_num(m['code_capacity'])} persons"))
    floor = _num(m.get("floor_area_m2"))
    if floor is not None:
        rows.append(("Floor area", f"{floor:,.1f} m²"))
    free = _num(m.get("free_area_m2"))
    if free is not None:
        share = f" ({free / floor * 100:.0f}%)" if floor else ""
        rows.append(("Free floor area", f"{free:,.1f} m²{share}"))
    if full and _num(m.get("circulation_area_m2")) is not None:
        rows.append(("Circulation area", f"{m['circulation_area_m2']:,.1f} m²"))
    if _num(m.get("m2_per_seat")) is not None:
        rows.append(("Area per seat", f"{m['m2_per_seat']:.2f} m²"))
    if "violations" in m or violations is not None:
        total, errors, warnings = violation_counts(m, violations)
        detail = f" ({errors} errors, {warnings} warnings)" if (errors or warnings) else ""
        rows.append(("Violations", f"{total}{detail}" if total else "none"))
    eg = egress_seconds(m)
    if eg is not None:
        rows.append(("Egress time (estimate)", f"{eg:.0f} s"))
    if full:
        for r in routes(m):
            mean, mx = _num(r.get("mean")), _num(r.get("max"))
            if mean is None:
                value = "not reachable" if r.get("status") == "blocked" else "-"
            else:
                value = f"{mean:.1f} m avg, {mx:.1f} m max" if mx is not None else f"{mean:.1f} m"
            rows.append((f"Walk: {r.get('name', 'route')}", value))
        for s in sightlines(m):
            share = _num(s.get("share"))
            rows.append((f"Sightline: {s.get('target', 'target')}",
                         f"{share * 100:.0f}% of seats clear" if share is not None else "-"))
    for key, value in m.items():
        if str(key) in _HANDLED or str(key).startswith("_"):
            continue
        if isinstance(value, bool):
            rows.append((humanize(str(key)), "yes" if value else "no"))
        elif isinstance(value, str):
            rows.append((humanize(str(key)), value))
        elif _num(value) is not None:
            rows.append((humanize(str(key)), fmt_num(value, 2)))
    return rows


# --------------------------------------------------------------------------------------------------------------
# page numbering
# --------------------------------------------------------------------------------------------------------------


def numbered_canvas(decorate: Callable[[rl_canvas.Canvas, int, int], None]) -> type[rl_canvas.Canvas]:
    """Canvas class that calls ``decorate(canvas, page_number, page_count)`` on every page at save time."""

    class _Numbered(rl_canvas.Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._page_states: list[dict[str, Any]] = []

        def showPage(self) -> None:  # noqa: N802 - reportlab API
            self._page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            count = len(self._page_states)
            for i, state in enumerate(self._page_states, start=1):
                self.__dict__.update(state)
                decorate(self, i, count)
                super().showPage()
            super().save()

    return _Numbered
