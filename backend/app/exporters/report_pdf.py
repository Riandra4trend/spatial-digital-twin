"""Option report PDF (DT-FR-45): cover, executive summary, comparison table and one section per option
(plan drawing, screenshots, metrics, top violations, comments, votes and decision).

The written summary is passed in (it may come from Gemini or a person); when it is missing a factual summary
is generated from the metrics. Everything else is computed deterministically from the options.
"""
from __future__ import annotations

import io
import math
import numbers
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Flowable, Frame, Image, KeepTogether, NextPageTemplate, PageBreak,
    PageTemplate, Paragraph, Spacer, Table, TableStyle,
)

from ..schemas.layout import Layout
from ._pdf_common import (
    ACCENT, BAD, GOOD, INK, MM, MUTED, RULE, SHADE, WARN, capacity_total, egress_seconds, esc, metric_rows,
    numbered_canvas, routes, sightlines, styles, violation_counts,
)
from .fonts import pdf_font_names, safe_text
from .pdf_plan import choose_scale
from .plan_draw import build_plan, draw_plan_pdf, fit_viewport

__all__ = ["PlanFlowable", "build_option_report"]

PAGE_W, PAGE_H = A4
MARGIN = 18 * MM
CONTENT_W = PAGE_W - 2 * MARGIN
MAX_IMAGE_PX = 1600
MAX_SCREENSHOTS = 4
MAX_VIOLATIONS = 10
MAX_COMMENTS = 12
OPTIONS_PER_TABLE = 4
# Report plans fill their boxes better with the intermediate architectural scales.
REPORT_SCALES = (20, 25, 50, 75, 100, 125, 150, 200, 250, 300, 400, 500, 750, 1000, 1250, 1500, 2000, 2500, 5000)
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
STATUS_COLORS = {
    "approved": GOOD, "accepted": GOOD, "selected": GOOD, "chosen": GOOD, "rejected": BAD, "declined": BAD,
    "proposed": ACCENT, "review": WARN, "in_review": WARN, "draft": MUTED, "archived": MUTED, "baseline": INK,
}


# --------------------------------------------------------------------------------------------------------------
# flowables
# --------------------------------------------------------------------------------------------------------------


class PlanFlowable(Flowable):
    """A plan drawing at the largest standard scale that fits the box, with a scale caption."""

    def __init__(self, layout: Layout, width: float, height: float, *, level_id: str | None = None,
                 show_labels: bool = True) -> None:
        super().__init__()
        self.width = width
        self.height = height
        self.drawing = build_plan(layout, level_id=level_id, show_labels=show_labels)

    def wrap(self, aw: float, ah: float) -> tuple[float, float]:
        self.width = min(self.width, aw)
        return self.width, self.height

    def draw(self) -> None:
        c = self.canv
        pad, caption_h = 2 * MM, 4 * MM
        aw, ah = self.width - 2 * pad, self.height - 2 * pad - caption_h
        d = self.drawing
        denom = choose_scale(d.width_m, d.height_m, aw, ah, d.margins_pt, scales=REPORT_SCALES)
        draw_plan_pdf(c, d, fit_viewport(d, pad, pad + caption_h, aw, ah, denominator=denom))
        c.saveState()
        c.setStrokeColor(RULE)
        c.setLineWidth(0.4)
        c.rect(0, 0, self.width, self.height)
        c.setFont(pdf_font_names()[0], 6.5)
        c.setFillColor(MUTED)
        c.drawRightString(self.width - pad, pad, f"Plan 1:{denom} (A4) · metres")
        c.restoreState()


def _hex(col: colors.Color) -> str:
    return "#" + col.hexval()[2:]


def _chip(status: str | None) -> str:
    s = (status or "").strip()
    if not s:
        return ""
    col = STATUS_COLORS.get(s.lower().replace(" ", "_"), ACCENT)
    return f"<font color='{_hex(col)}'><b>{esc(s.upper(), True)}</b></font>"


def _image_flowable(data: bytes, max_w: float, max_h: float) -> Flowable | None:
    """Validated, downscaled screenshot (JPEG when opaque) or ``None`` for unreadable bytes."""
    try:
        with PILImage.open(io.BytesIO(data)) as im:
            im.load()
            img = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
    except Exception:  # noqa: BLE001 - any decoder error means the screenshot is unusable
        return None
    if img.width < 2 or img.height < 2:
        return None
    if max(img.size) > MAX_IMAGE_PX:
        img.thumbnail((MAX_IMAGE_PX, MAX_IMAGE_PX), PILImage.LANCZOS)
    buf = io.BytesIO()
    if img.mode == "RGBA" and img.getextrema()[3][0] < 255:
        img.save(buf, format="PNG", optimize=True)
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=85, optimize=True)
    buf.seek(0)
    scale = min(max_w / img.width, max_h / img.height)
    return Image(buf, width=img.width * scale, height=img.height * scale)


def _markdown(text: str) -> list[Flowable]:
    """Light Markdown: ``#`` headings, ``-``/``*``/``1.`` bullets, ``**bold**``, ``*italic*``, `` `code` ``."""
    st = styles()
    out: list[Flowable] = []

    def inline(s: str) -> str:
        s = esc(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
        s = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"<i>\1</i>", s)
        s = re.sub(r"`([^`]+)`", r"<font name='Courier'>\1</font>", s)
        return s

    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            out.append(Paragraph(inline(" ".join(paragraph)), st["body"]))
            paragraph.clear()

    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            flush()
            continue
        m_head = re.match(r"^(#{1,6})\s+(.*)$", line)
        m_bullet = re.match(r"^(?:[-*•]|\d+[.)])\s+(.*)$", line)
        if m_head:
            flush()
            out.append(Paragraph(inline(m_head.group(2)), st["h3"]))
        elif m_bullet:
            flush()
            out.append(Paragraph(inline(m_bullet.group(1)), st["bullet"], bulletText="•"))
        else:
            paragraph.append(line)
    flush()
    return out


# --------------------------------------------------------------------------------------------------------------
# option data access (tolerant to partially filled dicts)
# --------------------------------------------------------------------------------------------------------------


def _opt_name(opt: Mapping[str, Any], i: int) -> str:
    return str(opt.get("name") or f"Option {i + 1}")


def _metrics(opt: Mapping[str, Any]) -> Mapping[str, Any]:
    m = opt.get("metrics") or {}
    if isinstance(m, Mapping) and isinstance(m.get("metrics"), Mapping):  # a full evaluate_layout() result
        return m["metrics"]
    return m if isinstance(m, Mapping) else {}


def _violations(opt: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    v = opt.get("violations")
    if v is None:
        m = opt.get("metrics") or {}
        v = m.get("violations") if isinstance(m, Mapping) and isinstance(m.get("violations"), list) else []
    return [x if isinstance(x, Mapping) else getattr(x, "model_dump", lambda: {})() for x in (v or [])]


def _layout(opt: Mapping[str, Any]) -> Layout | None:
    lay = opt.get("layout")
    if isinstance(lay, Layout):
        return lay
    if isinstance(lay, Mapping):
        try:
            return Layout.model_validate(lay)
        except Exception:  # noqa: BLE001 - an invalid layout only costs the plan drawing
            return None
    return None


def _votes(opt: Mapping[str, Any]) -> tuple[int, int]:
    v = opt.get("votes") or {}
    if not isinstance(v, Mapping):
        return 0, 0
    try:
        return int(v.get("up") or 0), int(v.get("down") or 0)
    except (TypeError, ValueError):
        return 0, 0


def _fmt_dt(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return value[:32]
    return ""


def _decision_text(decision: Any) -> str | None:
    if decision is None or decision == "" or decision == {}:
        return None
    if isinstance(decision, str):
        return decision
    if isinstance(decision, Mapping):
        verdict = decision.get("status") or decision.get("decision") or decision.get("outcome") or "decided"
        parts = [str(verdict).capitalize()]
        who = decision.get("by") or decision.get("decided_by") or decision.get("author")
        when = _fmt_dt(decision.get("at") or decision.get("decided_at") or decision.get("created_at"))
        if who:
            parts.append(f"by {who}")
        if when:
            parts.append(f"on {when}")
        note = decision.get("note") or decision.get("reason") or decision.get("comment") or decision.get("body")
        text = " ".join(parts)
        return f"{text}: {note}" if note else text
    return str(decision)


# --------------------------------------------------------------------------------------------------------------
# comparison
# --------------------------------------------------------------------------------------------------------------


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None or not isinstance(v, numbers.Real):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _derived_rows(options: Sequence[Mapping[str, Any]]) -> list[tuple[str, list[str], list[float | None], str]]:
    """(label, display values, numeric values, preference 'max'/'min'/'') per comparison row."""
    ms = [_metrics(o) for o in options]
    vs = [_violations(o) for o in options]
    rows: list[tuple[str, list[str], list[float | None], str]] = []
    rows.append(("Status", [str(o.get("status") or "-") for o in options], [None] * len(options), ""))
    cap = [capacity_total(m) for m in ms]
    rows.append(("Capacity (persons)", [f"{c:,.0f}" if c is not None else "-" for c in cap], cap, "max"))
    seats = [_num((m.get("capacity") or {}).get("seats")) if isinstance(m.get("capacity"), Mapping) else None
             for m in ms]
    if any(s is not None for s in seats) and seats != cap:
        rows.append(("Seats", [f"{s:,.0f}" if s is not None else "-" for s in seats], seats, "max"))
    floor = [_num(m.get("floor_area_m2")) for m in ms]
    if any(f is not None for f in floor):
        rows.append(("Floor area (m²)", [f"{f:,.1f}" if f is not None else "-" for f in floor], floor, ""))
    free = [_num(m.get("free_area_m2")) for m in ms]
    if any(f is not None for f in free):
        rows.append(("Free floor area (m²)", [f"{f:,.1f}" if f is not None else "-" for f in free], free, "max"))
    counts = [violation_counts(m, v) for m, v in zip(ms, vs)]
    rows.append(("Violations (errors / warnings)",
                 [f"{t}  ({e} / {w})" if t else "0" for t, e, w in counts],
                 [float(t) for t, _, _ in counts], "min"))
    names: list[str] = []
    for m in ms:
        for r in routes(m):
            n = str(r.get("name") or "route")
            if n not in names:
                names.append(n)
    for n in names:
        vals: list[float | None] = []
        shown: list[str] = []
        for m in ms:
            r = next((x for x in routes(m) if str(x.get("name") or "route") == n), None)
            mean = _num(r.get("mean")) if r else None
            mx = _num(r.get("max")) if r else None
            vals.append(mean)
            shown.append(f"{mean:.1f} / {mx:.1f}" if mean is not None and mx is not None else
                         (f"{mean:.1f}" if mean is not None else "-"))
        rows.append((f"Walk: {n} (avg / max m)", shown, vals, "min"))
    targets: list[str] = []
    for m in ms:
        for s in sightlines(m):
            t = str(s.get("target") or "target")
            if t not in targets:
                targets.append(t)
    for t in targets:
        vals = []
        for m in ms:
            s = next((x for x in sightlines(m) if str(x.get("target") or "target") == t), None)
            vals.append(_num(s.get("share")) if s else None)
        rows.append((f"Sightline: {t} (clear seats)", [f"{v * 100:.0f}%" if v is not None else "-" for v in vals],
                     vals, "max"))
    eg = [egress_seconds(m) for m in ms]
    if any(e is not None for e in eg):
        rows.append(("Egress time, estimate (s)", [f"{e:.0f}" if e is not None else "-" for e in eg], eg, "min"))
    votes = [_votes(o) for o in options]
    if any(u or d for u, d in votes):
        rows.append(("Votes (up / down)", [f"+{u} / -{d}" for u, d in votes], [float(u - d) for u, d in votes],
                     "max"))
    return rows


def _best_index(values: Sequence[float | None], pref: str) -> set[int]:
    nums = [(i, v) for i, v in enumerate(values) if v is not None]
    if not pref or len(nums) < 2:
        return set()
    target = max(v for _, v in nums) if pref == "max" else min(v for _, v in nums)
    if all(abs(v - target) < 1e-9 for _, v in nums):
        return set()  # everyone ties: nothing to highlight
    return {i for i, v in nums if abs(v - target) < 1e-9}


def _comparison_tables(options: Sequence[Mapping[str, Any]],
                       comparison: Sequence[Mapping[str, Any]] | None) -> list[Flowable]:
    st = styles()
    names = [_opt_name(o, i) for i, o in enumerate(options)]
    rows: list[tuple[str, list[str], set[int]]] = []
    if comparison:
        rows = _external_rows(comparison, names)
    if not rows:
        rows = [(label, shown, _best_index(vals, pref)) for label, shown, vals, pref in _derived_rows(options)]
    if not rows:
        return [Paragraph("No comparable metrics were provided.", st["muted"])]
    out: list[Flowable] = []
    n_cols = max(len(r[1]) for r in rows)
    col_names = names if len(names) >= n_cols else names + [f"Column {i + 1}" for i in range(len(names), n_cols)]
    for start in range(0, n_cols, OPTIONS_PER_TABLE):
        chunk = range(start, min(start + OPTIONS_PER_TABLE, n_cols))
        label_w = 62 * MM
        col_w = (CONTENT_W - label_w) / len(chunk)
        data: list[list[Any]] = [[Paragraph("<b>Metric</b>", st["cell_bold"])] +
                                 [Paragraph(esc(col_names[i], True), st["cell_bold"]) for i in chunk]]
        style = TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), pdf_font_names()[0]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("BACKGROUND", (0, 0), (-1, 0), SHADE),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, INK),
            ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ])
        for r_idx, (label, shown, best) in enumerate(rows, start=1):
            cells: list[Any] = [Paragraph(esc(label), st["cell"])]
            for i in chunk:
                value = shown[i] if i < len(shown) else "-"
                if i in best:
                    cells.append(Paragraph(f"<font color='{_hex(GOOD)}'><b>{esc(value, True)}</b></font>",
                                           st["cell"]))
                    style.add("BACKGROUND", (len(cells) - 1, r_idx), (len(cells) - 1, r_idx),
                              colors.HexColor("#e8f5e9"))
                elif label == "Status":
                    cells.append(Paragraph(_chip(value) or esc(value), st["cell"]))
                else:
                    cells.append(Paragraph(esc(value), st["cell"]))
            data.append(cells)
        table = Table(data, colWidths=[label_w] + [col_w] * len(chunk), repeatRows=1, hAlign="LEFT")
        table.setStyle(style)
        out += [table, Spacer(1, 4 * MM)]
    out.append(Paragraph("Best value per row highlighted in green. Walking distances follow the walkable floor "
                         "(person radius 0.25 m); egress times are hydraulic estimates, not a fire-safety "
                         "assessment.", st["tiny"]))
    return out


def _external_rows(comparison: Sequence[Mapping[str, Any]], names: list[str]) -> list[tuple[str, list[str], set[int]]]:
    """Accepts ``[{metric|label, values: list|dict, best?}]`` rows or per-option records ``[{name, ...}]``."""
    items = [c for c in comparison if isinstance(c, Mapping)]
    if not items:
        return []

    def fmt(v: Any) -> str:
        if v is None:
            return "-"
        if isinstance(v, float):
            return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) < 1e6 else f"{v:,.0f}"
        if isinstance(v, Mapping):
            return ", ".join(f"{k}: {fmt(x)}" for k, x in v.items())
        if isinstance(v, (list, tuple)):
            return ", ".join(fmt(x) for x in v)
        return str(v)

    rows: list[tuple[str, list[str], set[int]]] = []
    if all("values" in c for c in items):
        for c in items:
            label = str(c.get("metric") or c.get("label") or c.get("name") or "")
            vals = c.get("values")
            if isinstance(vals, Mapping):
                ordered = [vals.get(n) for n in names] if any(n in vals for n in names) else list(vals.values())
            elif isinstance(vals, (list, tuple)):
                ordered = list(vals)
            else:
                ordered = [vals]
            unit = c.get("unit")
            shown = [fmt(v) + (f" {unit}" if unit and v is not None else "") for v in ordered]
            best: set[int] = set()
            b = c.get("best")
            if isinstance(b, int) and not isinstance(b, bool):
                best = {b}
            elif isinstance(b, str) and b in names:
                best = {names.index(b)}
            elif isinstance(b, (list, tuple)):
                best = {x if isinstance(x, int) else names.index(x) for x in b if isinstance(x, int) or x in names}
            elif c.get("prefer") in ("max", "min"):
                best = _best_index([_num(v) for v in ordered], str(c["prefer"]))
            rows.append((label, shown, best))
        return rows
    if all(("name" in c or "option" in c) for c in items):
        keys: list[str] = []
        for c in items:
            for k in c:
                if k not in ("name", "option", "id", "option_id") and k not in keys:
                    keys.append(k)
        by_name = {str(c.get("name") or c.get("option")): c for c in items}
        ordered = [by_name.get(n, {}) for n in names] if all(n in by_name for n in names) else items
        for k in keys:
            rows.append((str(k).replace("_", " ").capitalize(), [fmt(c.get(k)) for c in ordered], set()))
        return rows
    keys = []
    for c in items:
        for k in c:
            if k not in keys:
                keys.append(k)
    for c in items:
        label = str(c.get(keys[0]))
        rows.append((label, [fmt(c.get(k)) for k in keys[1:]], set()))
    return rows


# --------------------------------------------------------------------------------------------------------------
# summary
# --------------------------------------------------------------------------------------------------------------


def _auto_summary(space_name: str, options: Sequence[Mapping[str, Any]]) -> list[Flowable]:
    st = styles()
    names = [_opt_name(o, i) for i, o in enumerate(options)]
    ms = [_metrics(o) for o in options]
    out = [Paragraph(esc(f"This report compares {len(options)} layout option{'s' if len(options) != 1 else ''} "
                         f"for {space_name}. All figures are computed from the digital twin of the space."),
                     st["body"])]
    bullets: list[str] = []

    def best(values: list[float | None], pref: str) -> tuple[list[str], float] | None:
        nums = [(n, v) for n, v in zip(names, values) if v is not None]
        if not nums:
            return None
        target = max(v for _, v in nums) if pref == "max" else min(v for _, v in nums)
        return [n for n, v in nums if abs(v - target) < 1e-9], target

    cap = best([capacity_total(m) for m in ms], "max")
    if cap:
        bullets.append(f"Highest capacity: {', '.join(cap[0])} ({cap[1]:,.0f} persons).")
    free = best([_num(m.get("free_area_m2")) for m in ms], "max")
    if free:
        bullets.append(f"Most free floor area: {', '.join(free[0])} ({free[1]:,.1f} m²).")
    counts = [float(violation_counts(m, _violations(o))[0]) for m, o in zip(ms, options)]
    if all(c == 0 for c in counts):
        bullets.append("Every option passes the configured constraint checks (no violations).")
    else:
        fewest = best(counts, "min")
        if fewest:
            bullets.append(f"Fewest rule violations: {', '.join(fewest[0])} ({fewest[1]:.0f}).")
    eg = best([egress_seconds(m) for m in ms], "min")
    if eg and len(options) > 1:
        bullets.append(f"Fastest estimated egress: {', '.join(eg[0])} ({eg[1]:.0f} s).")
    votes = [(n, *_votes(o)) for n, o in zip(names, options)]
    if any(u or d for _, u, d in votes):
        top = max(votes, key=lambda x: x[1] - x[2])
        bullets.append(f"Team votes favour {top[0]} (+{top[1]} / -{top[2]}).")
    for n, o in zip(names, options):
        d = _decision_text(o.get("decision"))
        if d:
            bullets.append(f"Decision on {n}: {d}.")
    out += [Paragraph(esc(b), st["bullet"], bulletText="•") for b in bullets]
    out.append(Spacer(1, 2 * MM))
    out.append(Paragraph("Summary generated automatically from the computed metrics.", st["tiny"]))
    return out


# --------------------------------------------------------------------------------------------------------------
# per-option section
# --------------------------------------------------------------------------------------------------------------


def _option_section(opt: Mapping[str, Any], index: int) -> list[Flowable]:
    st = styles()
    name = _opt_name(opt, index)
    out: list[Flowable] = []
    head = f"Option {index + 1}: {esc(name, True)}" if not name.lower().startswith("option") else esc(name, True)
    chip = _chip(opt.get("status"))
    out.append(Paragraph(head + (f" &nbsp;&nbsp;<font size='9'>{chip}</font>" if chip else ""), st["h2"]))
    up, down = _votes(opt)
    meta = [f"Votes: +{up} / -{down}"]
    decision = _decision_text(opt.get("decision"))
    out.append(Paragraph(esc(" · ".join(meta)), st["muted"]))
    if decision:
        box = Table([[Paragraph(f"<b>Decision</b>: {esc(decision)}", st["body"])]], colWidths=[CONTENT_W])
        box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#eef4f9")),
                                 ("LINEBEFORE", (0, 0), (0, -1), 2.5, ACCENT),
                                 ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        out += [Spacer(1, 2 * MM), box]
    out.append(Spacer(1, 3 * MM))

    layout = _layout(opt)
    if layout is not None:
        out.append(PlanFlowable(layout, CONTENT_W, 112 * MM))
        out.append(Spacer(1, 3 * MM))
    else:
        out.append(Paragraph("Plan not available for this option.", st["muted"]))

    # screenshots (2 per row)
    raw_images = [b for b in (opt.get("images") or []) if isinstance(b, (bytes, bytearray))][:MAX_SCREENSHOTS]
    pics = [p for p in (_image_flowable(bytes(b), CONTENT_W / 2 - 3 * MM, 62 * MM) for b in raw_images)
            if p is not None]
    skipped = len(raw_images) - len(pics)
    if pics:
        out.append(CondPageBreak(70 * MM))
        out.append(Paragraph("Views", st["h3"]))
        grid = [pics[i:i + 2] + [""] * (2 - len(pics[i:i + 2])) for i in range(0, len(pics), 2)]
        t = Table(grid, colWidths=[CONTENT_W / 2] * 2, hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        out.append(t)
    if skipped:
        out.append(Paragraph(f"{skipped} screenshot(s) could not be read and were left out.", st["tiny"]))

    # metrics
    rows = metric_rows(_metrics(opt), full=True, violations=_violations(opt))
    if rows:
        data = [[Paragraph(esc(k), st["cell"]), Paragraph(esc(v), st["cell_bold"])] for k, v in rows]
        t = Table(data, colWidths=[CONTENT_W * 0.45, CONTENT_W * 0.55], hAlign="LEFT")
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                               ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        out.append(KeepTogether([Paragraph("Metrics", st["h3"]), t]))

    # violations
    viol = sorted(_violations(opt), key=lambda v: (SEVERITY_ORDER.get(str(v.get("severity")), 3),
                                                   str(v.get("rule")), str(v.get("message"))))
    out.append(Paragraph("Top violations", st["h3"]))
    if not viol:
        out.append(Paragraph("No violations: the option passes the configured checks.", st["body"]))
    else:
        data = [[Paragraph("<b>Severity</b>", st["cell_bold"]), Paragraph("<b>Rule</b>", st["cell_bold"]),
                 Paragraph("<b>Finding</b>", st["cell_bold"])]]
        for v in viol[:MAX_VIOLATIONS]:
            sev = str(v.get("severity") or "info")
            col = {"error": BAD, "warning": WARN}.get(sev, MUTED)
            data.append([Paragraph(f"<font color='{_hex(col)}'><b>{esc(sev.upper(), True)}</b></font>", st["cell"]),
                         Paragraph(esc(str(v.get("rule") or "").replace("_", " ")), st["cell"]),
                         Paragraph(esc(v.get("message") or ""), st["cell"])])
        t = Table(data, colWidths=[20 * MM, 32 * MM, CONTENT_W - 52 * MM], repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), SHADE), ("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        out.append(t)
        if len(viol) > MAX_VIOLATIONS:
            out.append(Paragraph(f"…and {len(viol) - MAX_VIOLATIONS} more.", st["tiny"]))

    # comments
    comments = [c for c in (opt.get("comments") or []) if isinstance(c, Mapping)]
    out.append(Paragraph("Comments", st["h3"]))
    if not comments:
        out.append(Paragraph("No comments yet.", st["muted"]))
    for cm in comments[:MAX_COMMENTS]:
        who = esc(cm.get("author") or "Anonymous", True)
        when = esc(_fmt_dt(cm.get("created_at")))
        body = esc(cm.get("body") or "").replace("\n", "<br/>")
        out.append(Paragraph(f"<b>{who}</b> <font color='{_hex(MUTED)}' size='7'>{when}</font><br/>{body}",
                             st["body"]))
    if len(comments) > MAX_COMMENTS:
        out.append(Paragraph(f"…and {len(comments) - MAX_COMMENTS} earlier comments.", st["tiny"]))
    return out


# --------------------------------------------------------------------------------------------------------------
# document
# --------------------------------------------------------------------------------------------------------------


def build_option_report(*, space_name: str, options: list[dict], comparison: list[dict] | None = None,
                        summary_text: str | None = None, generated_by: str | None = None,
                        generated_at: datetime | None = None) -> bytes:
    """Build the option report PDF (A4 portrait).

    Each option dict: ``name, status, layout (Layout or dict), metrics (dict), violations (list[dict]),
    images (list[bytes] PNG/JPEG screenshots), comments (list[{author, body, created_at}]),
    votes ({up, down}), decision (optional str or dict)``. Missing keys are tolerated.

    Raises:
        ValueError: when ``options`` is empty.
    """
    if not options:
        raise ValueError("the report needs at least one option")
    st = styles()
    regular, bold = pdf_font_names()
    when = (generated_at or datetime.now(timezone.utc))
    date_text = when.strftime("%Y-%m-%d %H:%M UTC") if when.tzinfo else when.strftime("%Y-%m-%d %H:%M")
    space = safe_text(space_name or "Space")
    author = safe_text(generated_by) if generated_by else None

    def cover_page(c: Any, doc: Any) -> None:
        c.saveState()
        c.setFillColor(ACCENT)
        c.rect(0, PAGE_H - 70 * MM, PAGE_W, 70 * MM, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont(bold, 26)
        c.drawString(MARGIN, PAGE_H - 34 * MM, "Layout options report")
        c.setFont(regular, 13)
        c.drawString(MARGIN, PAGE_H - 46 * MM, space[:80])
        c.setFont(regular, 9)
        c.drawString(MARGIN, PAGE_H - 56 * MM, safe_text(f"{date_text}" + (f" · prepared by {author}" if author else "")))
        c.setFillColor(MUTED)
        c.setFont(regular, 7)
        c.drawString(MARGIN, 10 * MM, safe_text("Spatial Digital Twin · not survey-grade: dimensions ±2% with a "
                                                "reference distance, ±5% automatic"))
        c.restoreState()

    def body_page(c: Any, doc: Any) -> None:
        c.saveState()
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.line(MARGIN, PAGE_H - 12 * MM, PAGE_W - MARGIN, PAGE_H - 12 * MM)
        c.setFont(bold, 8)
        c.setFillColor(INK)
        c.drawString(MARGIN, PAGE_H - 10.5 * MM, safe_text(space[:70], True))
        c.setFont(regular, 8)
        c.setFillColor(MUTED)
        c.drawRightString(PAGE_W - MARGIN, PAGE_H - 10.5 * MM, "Layout options report")
        c.line(MARGIN, 13 * MM, PAGE_W - MARGIN, 13 * MM)
        c.drawString(MARGIN, 9 * MM, safe_text(date_text + (f" · {author}" if author else "")))
        c.restoreState()

    def page_numbers(c: Any, page: int, count: int) -> None:
        if page == 1:
            return
        c.saveState()
        c.setFont(regular, 8)
        c.setFillColor(MUTED)
        c.drawRightString(PAGE_W - MARGIN, 9 * MM, f"Page {page} of {count}")
        c.restoreState()

    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=18 * MM,
                          bottomMargin=18 * MM, title=f"Layout options report - {space}",
                          author=author or "Spatial Digital Twin", subject="Layout option comparison",
                          creator="Spatial Digital Twin exporter")
    cover_frame = Frame(MARGIN, 18 * MM, CONTENT_W, PAGE_H - 70 * MM - 26 * MM, id="cover")
    body_frame = Frame(MARGIN, 18 * MM, CONTENT_W, PAGE_H - 36 * MM, id="body")
    doc.addPageTemplates([PageTemplate(id="cover", frames=[cover_frame], onPage=cover_page),
                          PageTemplate(id="body", frames=[body_frame], onPage=body_page)])

    story: list[Flowable] = []
    # cover: option overview with thumbnails
    story.append(Paragraph(f"{len(options)} option{'s' if len(options) != 1 else ''} compared", st["h2"]))
    cards: list[list[Any]] = []
    row: list[Any] = []
    thumb_w = CONTENT_W / 2 - 4 * MM
    for i, opt in enumerate(options[:6]):
        lay = _layout(opt)
        m = _metrics(opt)
        cap = capacity_total(m)
        total, errors, warnings = violation_counts(m, _violations(opt))
        caption = (f"<b>{esc(_opt_name(opt, i), True)}</b> {_chip(opt.get('status'))}<br/>"
                   f"<font size='7' color='{_hex(MUTED)}'>"
                   f"{esc(f'{cap:,.0f} persons' if cap is not None else 'capacity n/a')} · "
                   f"{esc(f'{total} violations' if total else 'no violations')}</font>")
        cell = [PlanFlowable(lay, thumb_w, 58 * MM, show_labels=False)] if lay is not None else []
        cell.append(Paragraph(caption, st["small"]))
        row.append(cell)
        if len(row) == 2:
            cards.append(row)
            row = []
    if row:
        cards.append(row + [""] * (2 - len(row)))
    if cards:
        grid = Table(cards, colWidths=[CONTENT_W / 2] * 2, hAlign="LEFT")
        grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
        story.append(grid)
    if len(options) > 6:
        story.append(Paragraph(f"…and {len(options) - 6} more options inside.", st["muted"]))
    story += [NextPageTemplate("body"), PageBreak()]

    # executive summary
    story.append(Paragraph("Executive summary", st["h2"]))
    story += _markdown(summary_text) if summary_text and summary_text.strip() else _auto_summary(space, options)
    story.append(Spacer(1, 6 * MM))

    # comparison
    story.append(CondPageBreak(60 * MM))
    story.append(Paragraph("Comparison", st["h2"]))
    story += _comparison_tables(options, comparison)

    # one section per option
    for i, opt in enumerate(options):
        story.append(PageBreak())
        story += _option_section(opt, i)

    doc.build(story, canvasmaker=numbered_canvas(page_numbers))
    return buf.getvalue()
