"""Dimensioned plan PDF (DT-FR-70).

One sheet per level: the plan at the largest standard scale that fits (1:20 … 1:1000), dimension strings
(overall room extents, exterior wall lengths, door widths), furniture outlines with labels / schedule tags,
shaded zones, scale bar, legend, optional metrics and a title block with the accuracy disclaimer. The
furniture schedule continues on extra sheets when it does not fit next to the plan.
"""
from __future__ import annotations

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from reportlab.lib import colors
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Flowable, Frame, Paragraph, Spacer, Table, TableStyle

from ..library.catalog import category_props
from ..schemas.layout import Layout
from ._common import humanize, layout_name, levels_with_content, object_type_name
from ._pdf_common import (
    INK, MM, MUTED, RULE, SHADE, esc, metric_rows, numbered_canvas, paper_size, styles,
)
from .fonts import pdf_font_names, safe_text
from .plan_draw import LegendEntry, build_plan, draw_legend_symbol, draw_plan_pdf, fit_viewport, scale_k

__all__ = ["DISCLAIMER", "STANDARD_SCALES", "ScheduleRow", "choose_scale", "export_plan_pdf", "furniture_schedule"]

STANDARD_SCALES: tuple[int, ...] = (20, 50, 100, 200, 250, 500, 1000)
FALLBACK_SCALES: tuple[int, ...] = (2000, 2500, 5000, 10000, 20000, 50000)
DISCLAIMER = "Not survey-grade. Dimensions ±2% with a reference distance, ±5% automatic."
TITLE_BLOCK_H = 60 * MM


# --------------------------------------------------------------------------------------------------------------
# furniture schedule
# --------------------------------------------------------------------------------------------------------------


@dataclass
class ScheduleRow:
    tag: str
    name: str
    category: str
    size: tuple[float, float, float]
    shape: str
    count: int
    seats: int
    labels: list[str] = field(default_factory=list)
    object_ids: list[str] = field(default_factory=list)

    @property
    def size_text(self) -> str:
        w, d, h = self.size
        if self.shape == "round" and abs(w - d) < 1e-3:
            return f"Ø{w:.2f} × {h:.2f}"
        return f"{w:.2f} × {d:.2f} × {h:.2f}"


def _tag(i: int) -> str:
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def furniture_schedule(layout: Layout) -> list[ScheduleRow]:
    """Objects grouped by type and size (all levels), tagged A, B, C … in category order."""
    groups: dict[tuple, ScheduleRow] = {}
    for o in layout.objects:
        size = (round(o.size[0], 2), round(o.size[1], 2), round(o.size[2], 2))
        name = object_type_name(o)
        key = (o.category, name, size, o.shape)
        row = groups.get(key)
        if row is None:
            row = groups[key] = ScheduleRow("", name, o.category, size, o.shape, 0, 0)
        row.count += 1
        row.seats += o.seats
        row.object_ids.append(o.id)
        if o.label and o.label not in row.labels:
            row.labels.append(o.label)

    def order(r: ScheduleRow) -> tuple:
        return (category_props(r.category).overlay, r.category, r.name, r.size)

    rows = sorted(groups.values(), key=order)
    for i, r in enumerate(rows):
        r.tag = _tag(i)
    return rows


# --------------------------------------------------------------------------------------------------------------
# scale
# --------------------------------------------------------------------------------------------------------------


def choose_scale(width_m: float, height_m: float, avail_w_pt: float, avail_h_pt: float,
                 margins_pt: Sequence[float] = (0.0, 0.0, 0.0, 0.0),
                 scales: Sequence[int] = STANDARD_SCALES) -> int:
    """Largest standard scale (smallest denominator) at which the plan plus its margins fits the area.

    Falls back to coarser non-standard scales (1:2000 …) for very large sites.
    """
    ml, mb, mr, mt = margins_pt
    for denom in sorted(scales) + [s for s in FALLBACK_SCALES if s > max(scales)]:
        k = scale_k(denom)
        if width_m * k + ml + mr <= avail_w_pt + 1e-6 and height_m * k + mb + mt <= avail_h_pt + 1e-6:
            return denom
    return FALLBACK_SCALES[-1]


def _nice_bar_length(denom: int, target_mm: float = 50.0) -> float:
    metres = target_mm * denom / 1000.0
    best = 1.0
    for m in (0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000):
        if m <= metres * 1.25:
            best = float(m)
    return best


def _draw_scale_bar(c: Any, x: float, y: float, denom: int, paper_name: str) -> None:
    regular, bold = pdf_font_names()
    length_m = _nice_bar_length(denom)
    k = scale_k(denom)
    total = length_m * k
    n = 5 if length_m in (5, 50, 500, 5000) else 4
    seg = total / n
    c.saveState()
    c.setLineWidth(0.4)
    c.setStrokeColor(INK)
    for i in range(n):
        c.setFillColor(INK if i % 2 == 0 else colors.white)
        c.rect(x + i * seg, y, seg, 2.2 * MM, stroke=1, fill=1)
    c.setFillColor(INK)
    c.setFont(regular, 6.5)
    for i in (0, n // 2, n) if n % 2 == 0 else (0, n):
        value = length_m * i / n
        label = f"{value:g}"
        c.drawCentredString(x + i * seg, y + 3.2 * MM, label)
    c.drawString(x + total + 2 * MM, y + 0.4 * MM, "m")
    c.setFont(bold, 8)
    c.drawString(x + total + 8 * MM, y + 0.2 * MM, f"SCALE 1:{denom}")
    c.setFont(regular, 6.5)
    c.setFillColor(MUTED)
    c.drawString(x + total + 8 * MM + stringWidth(f"SCALE 1:{denom}", bold, 8) + 3 * MM, y + 0.4 * MM,
                 safe_text(f"@ {paper_name} · units: metres"))
    c.restoreState()


# --------------------------------------------------------------------------------------------------------------
# panel flowables
# --------------------------------------------------------------------------------------------------------------


class _Swatch(Flowable):
    def __init__(self, entry: LegendEntry, width: float = 10 * MM, height: float = 3.6 * MM) -> None:
        super().__init__()
        self.entry = entry
        self.width = width
        self.height = height

    def wrap(self, aw: float, ah: float) -> tuple[float, float]:
        return self.width, self.height

    def draw(self) -> None:
        draw_legend_symbol(self.canv, self.entry, 0, 0, self.width, self.height)


def _table_style(header: bool = True) -> TableStyle:
    regular, bold = pdf_font_names()
    cmds: list[tuple] = [
        ("FONTNAME", (0, 0), (-1, -1), regular),
        ("FONTSIZE", (0, 0), (-1, -1), 6.8),
        ("LEADING", (0, 0), (-1, -1), 8.2),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.6),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE),
    ]
    if header:
        cmds += [("FONTNAME", (0, 0), (-1, 0), bold), ("BACKGROUND", (0, 0), (-1, 0), SHADE),
                 ("TEXTCOLOR", (0, 0), (-1, 0), INK)]
    return TableStyle(cmds)


def _legend_flowables(entries: Sequence[LegendEntry], width: float) -> list[Flowable]:
    if not entries:
        return []
    st = styles()
    cells = [[_Swatch(e), Paragraph(esc(e.label), st["cell"])] for e in entries]
    per_row = 2 if width > 60 * MM else 1
    rows = []
    for i in range(0, len(cells), per_row):
        row = []
        for j in range(per_row):
            row += cells[i + j] if i + j < len(cells) else ["", ""]
        rows.append(row)
    col = width / per_row
    table = Table(rows, colWidths=[12 * MM, col - 12 * MM] * per_row, hAlign="LEFT")
    style = _table_style(header=False)
    style.add("LINEBELOW", (0, 0), (-1, -1), 0, colors.white)
    table.setStyle(style)
    return [Paragraph("LEGEND", st["panel_h"]), table, Spacer(1, 2 * MM)]


def _metrics_flowables(metrics: Mapping[str, Any] | None, width: float) -> list[Flowable]:
    rows = metric_rows(metrics, full=False) if metrics else []
    if not rows:
        return []
    st = styles()
    data = [[Paragraph(esc(k), st["cell"]), Paragraph(esc(v), st["cell_bold"])] for k, v in rows]
    table = Table(data, colWidths=[width * 0.48, width * 0.52], hAlign="LEFT")
    table.setStyle(_table_style(header=False))
    return [Paragraph("METRICS", st["panel_h"]), table, Spacer(1, 2 * MM)]


def _schedule_table(rows: Sequence[ScheduleRow], width: float, wide: bool = False,
                    caption: str = "FURNITURE SCHEDULE") -> Table:
    """Schedule table; row 0 is a caption and row 1 the header, both repeated when the table splits."""
    st = styles()
    header = ["Tag", "Item", "W × D × H (m)", "Qty"]
    if wide:
        header = ["Tag", "Item", "Category", "W × D × H (m)", "Seats", "Qty", "Labels"]
    data: list[list[Any]] = [[Paragraph(esc(caption, True), st["panel_h"])] + [""] * (len(header) - 1)]
    data.append([Paragraph(esc(h, True), st["cell_bold"]) for h in header])
    for r in rows:
        if wide:
            data.append([
                Paragraph(esc(r.tag, True), st["cell_bold"]), Paragraph(esc(r.name), st["cell"]),
                Paragraph(esc(humanize(r.category)), st["cell"]), Paragraph(esc(r.size_text), st["cell"]),
                Paragraph(esc(r.seats or "-"), st["cell"]), Paragraph(esc(r.count), st["cell_bold"]),
                Paragraph(esc(", ".join(r.labels)[:300]), st["cell"]),
            ])
        else:
            item = esc(r.name)
            if r.labels:
                labels = ", ".join(r.labels)
                item += f"<br/><font size='5.8' color='#6b6b6b'>{esc(labels[:120])}</font>"
            data.append([Paragraph(esc(r.tag, True), st["cell_bold"]), Paragraph(item, st["cell"]),
                         Paragraph(esc(r.size_text), st["cell"]), Paragraph(esc(r.count), st["cell_bold"])])
    if wide:
        fr = [0.05, 0.25, 0.11, 0.15, 0.07, 0.06, 0.31]
    else:
        fr = [0.10, 0.48, 0.30, 0.12]
    table = Table(data, colWidths=[width * f for f in fr], repeatRows=2, hAlign="LEFT")
    style = _table_style(header=False)
    style.add("SPAN", (0, 0), (-1, 0))
    style.add("LINEBELOW", (0, 0), (-1, 0), 0, colors.white)
    style.add("BACKGROUND", (0, 1), (-1, 1), SHADE)
    style.add("LINEBELOW", (0, 1), (-1, 1), 0.5, INK)
    table.setStyle(style)
    return table


# --------------------------------------------------------------------------------------------------------------
# sheet
# --------------------------------------------------------------------------------------------------------------


@dataclass
class _Sheet:
    W: float
    H: float
    margin: float
    landscape: bool

    @property
    def frame(self) -> tuple[float, float, float, float]:
        m = self.margin
        return (m, m, self.W - 2 * m, self.H - 2 * m)

    @property
    def panel(self) -> tuple[float, float, float, float]:
        m = self.margin
        if self.landscape:
            pw = min(max(self.W * 0.21, 72 * MM), 110 * MM)
            return (self.W - m - pw, m, pw, self.H - 2 * m)
        ph = min(max(self.H * 0.27, 90 * MM), 140 * MM)
        return (m, m, self.W - 2 * m, ph)

    @property
    def title_block(self) -> tuple[float, float, float, float]:
        px, py, pw, ph = self.panel
        if self.landscape:
            return (px, py, pw, TITLE_BLOCK_H)
        tw = min(max(pw * 0.36, 80 * MM), 120 * MM)
        return (px + pw - tw, py, tw, ph)

    @property
    def drawing_area(self) -> tuple[float, float, float, float]:
        m = self.margin
        px, py, pw, ph = self.panel
        bottom_strip, top_strip, pad = 13 * MM, 9 * MM, 4 * MM
        if self.landscape:
            x0, y0 = m + pad, m + bottom_strip
            return (x0, y0, px - pad - x0, self.H - m - top_strip - y0)
        x0, y0 = m + pad, py + ph + bottom_strip
        return (x0, y0, self.W - m - pad - x0, self.H - m - top_strip - y0)

    def panel_frames(self) -> list[tuple[float, float, float, float]]:
        """Frames for legend / metrics / schedule flowables on the first sheet of each level."""
        px, py, pw, ph = self.panel
        pad = 3 * MM
        if self.landscape:
            return [(px + pad, py + TITLE_BLOCK_H + pad, pw - 2 * pad, ph - TITLE_BLOCK_H - 2 * pad)]
        tx, _, tw, _ = self.title_block
        left_w = (tx - px) * 0.45
        return [(px + pad, py + pad, left_w - 2 * pad, ph - 2 * pad),
                (px + left_w + pad, py + pad, tx - px - left_w - 2 * pad, ph - 2 * pad)]


def _draw_frame(c: Any, sheet: _Sheet) -> None:
    x, y, w, h = sheet.frame
    c.saveState()
    c.setStrokeColor(INK)
    c.setLineWidth(0.8)
    c.rect(x, y, w, h)
    px, py, pw, ph = sheet.panel
    c.setLineWidth(0.5)
    if sheet.landscape:
        c.line(px, py, px, py + ph)
    else:
        c.line(px, py + ph, px + pw, py + ph)
        tx = sheet.title_block[0]
        c.line(tx, py, tx, py + ph)
    c.restoreState()


def _draw_title_block(c: Any, sheet: _Sheet, *, title: str, subtitle: str | None, space: str, date: str,
                      scale: str, level: str) -> tuple[float, float]:
    """Draws the title block; returns the position where the sheet number is written later."""
    regular, bold = pdf_font_names()
    st = styles()
    x, y, w, h = sheet.title_block
    pad = 3 * MM
    c.saveState()
    c.setStrokeColor(INK)
    c.setLineWidth(0.5)
    c.line(x, y + h, x + w, y + h)
    # bottom: disclaimer + generator
    disc = Paragraph(f"<b>{esc(DISCLAIMER)}</b>", styles()["tiny"])
    _, dh = disc.wrap(w - 2 * pad, 20 * MM)
    disc.drawOn(c, x + pad, y + pad + 3.2 * MM)
    c.setFont(regular, 5.8)
    c.setFillColor(MUTED)
    c.drawString(x + pad, y + pad, safe_text("Generated by Spatial Digital Twin · plan coordinates in metres"))
    grid_top = y + pad + 3.2 * MM + dh + 2 * MM
    # info grid (2 rows x 3 columns)
    row_h = 8.2 * MM
    cells = [("DATE", date), ("SCALE", scale), ("UNITS", "m"), ("LEVEL", level), ("SHEET", "")]
    cols = 3
    sheet_pos = (x + pad, grid_top)
    c.setLineWidth(0.3)
    c.setStrokeColor(RULE)
    for i, (label, value) in enumerate(cells):
        r, col = divmod(i, cols)
        cw = w / cols
        cx = x + col * cw
        cy = grid_top + (1 - r) * row_h
        c.rect(cx, cy, cw if not (i == len(cells) - 1) else w - col * cw, row_h, stroke=1, fill=0)
        c.setFillColor(MUTED)
        c.setFont(regular, 5.5)
        c.drawString(cx + 1.6 * MM, cy + row_h - 2.6 * MM, label)
        c.setFillColor(INK)
        c.setFont(bold, 7.5)
        c.drawString(cx + 1.6 * MM, cy + 1.8 * MM, safe_text(value, True)[:40])
        if label == "SHEET":
            sheet_pos = (cx + 1.6 * MM, cy + 1.8 * MM)
    top = grid_top + 2 * row_h + 2 * MM
    # title, subtitle, space name
    avail = y + h - pad - top
    parts = [Paragraph(esc(title, True), styles()["h3"].clone("tb_title", fontSize=11.5, leading=13.5,
                                                              spaceBefore=0, spaceAfter=0))]
    if subtitle:
        parts.append(Paragraph(esc(subtitle), st["small"]))
    if space:
        parts.append(Paragraph(esc(space), st["tiny"]))
    cursor = y + h - pad
    for p in parts:
        _, ph_ = p.wrap(w - 2 * pad, avail)
        if cursor - ph_ < top:
            break
        p.drawOn(c, x + pad, cursor - ph_)
        cursor -= ph_ + 1.2 * MM
    c.restoreState()
    return sheet_pos


def _fill(frame: Frame, canv: Any, flowables: Sequence[Flowable]) -> list[Flowable]:
    """Draw flowables into a frame, splitting the first one that does not fit; returns what is left."""
    rest = list(flowables)
    while rest:
        f = rest[0]
        if frame.add(f, canv):
            rest.pop(0)
            continue
        parts = frame.split(f, canv)
        if len(parts) >= 2 and frame.add(parts[0], canv):
            rest = list(parts[1:]) + rest[1:]
        break
    return rest


def _draw_schedule(frame: Frame, canv: Any, rows: Sequence[ScheduleRow], *, wide: bool, caption: str) -> int:
    """Draw as many schedule rows as fit (caption + header repeat on split); returns the number drawn."""
    if not rows:
        return 0
    table = _schedule_table(rows, frame._aW, wide=wide, caption=caption)
    if frame.add(table, canv):
        return len(rows)
    parts = frame.split(table, canv)
    if len(parts) >= 2 and frame.add(parts[0], canv):
        return max(0, len(parts[0]._cellvalues) - 2)
    return 0


def export_plan_pdf(layout: Layout, *, title: str, subtitle: str | None = None,
                    metrics: Mapping[str, Any] | None = None, paper: str = "A3", orientation: str = "landscape",
                    generated_at: datetime | None = None) -> bytes:
    """Dimensioned floor plan as PDF bytes.

    Args:
        layout: The layout; every level with content gets its own sheet (same scale on all sheets).
        title / subtitle: Title block text.
        metrics: Optional metrics (``evaluate_layout(...)["metrics"]`` or a flat dict) shown as a table.
        paper: A0-A5, Letter, Legal, Tabloid, ANSI B/C/D. orientation: ``landscape`` or ``portrait``.
        generated_at: Date shown in the title block (default: now, UTC).

    Raises:
        ValueError: unknown paper size or orientation.
    """
    W, H = paper_size(paper, orientation)
    landscape = W >= H
    margin = (8 if min(W, H) < 240 * MM else 10) * MM
    sheet = _Sheet(W, H, margin, landscape)
    paper_name = (paper or "A3").strip().upper()
    date = (generated_at or datetime.now(timezone.utc)).date().isoformat()
    title = (title or "").strip() or layout_name(layout, "Floor plan")
    space = layout_name(layout, "")
    regular, bold = pdf_font_names()

    schedule = furniture_schedule(layout)
    tags = {oid: r.tag for r in schedule for oid in r.object_ids}
    level_ids = levels_with_content(layout)
    drawings = [build_plan(layout, level_id=lid, show_dimensions=True, tags=tags) for lid in level_ids]
    ax, ay, aw, ah = sheet.drawing_area
    denom = max(choose_scale(d.width_m, d.height_m, aw, ah, d.margins_pt) for d in drawings)
    scale_text = f"1:{denom} @ {paper_name}"
    sheet_marks: list[tuple[float, float]] = []

    def decorate(c: Any, page: int, count: int) -> None:
        if page - 1 < len(sheet_marks):
            x, y = sheet_marks[page - 1]
            c.saveState()
            c.setFont(bold, 7.5)
            c.setFillColor(INK)
            c.drawString(x, y, f"{page} of {count}")
            c.restoreState()

    buf = io.BytesIO()
    c = numbered_canvas(decorate)(buf, pagesize=(W, H), pageCompression=1)
    c.setTitle(safe_text(title))
    c.setAuthor("Spatial Digital Twin")
    c.setSubject(safe_text(subtitle or "Floor plan"))
    c.setCreator("Spatial Digital Twin exporter")
    c.setKeywords("floor plan, layout, dimensions")

    caption = "FURNITURE SCHEDULE" + (" (ALL LEVELS)" if len(level_ids) > 1 else "")
    remaining_rows: list[ScheduleRow] = list(schedule)
    for i, (lid, drawing) in enumerate(zip(level_ids, drawings)):
        lv = layout.level(lid)
        _draw_frame(c, sheet)
        draw_plan_pdf(c, drawing, fit_viewport(drawing, ax, ay, aw, ah, denominator=denom))
        heading = f"Floor plan · {lv.name}" + (f" (+{lv.elevation:.2f} m)" if lv.elevation else "")
        c.setFont(bold, 10)
        c.setFillColor(INK)
        c.drawString(ax, sheet.frame[1] + sheet.frame[3] - 6.5 * MM, safe_text(heading, True))
        _draw_scale_bar(c, ax, ay - 10 * MM, denom, paper_name)
        sheet_marks.append(_draw_title_block(c, sheet, title=title, subtitle=subtitle, space=space, date=date,
                                             scale=scale_text, level=lv.name))
        frames = [Frame(fx, fy, fw, fh, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
                  for fx, fy, fw, fh in sheet.panel_frames()]
        info: list[Flowable] = _legend_flowables(drawing.legend, frames[0]._aW)
        if i == 0:
            info += _metrics_flowables(metrics, frames[0]._aW)
        left = _fill(frames[0], c, info)
        if left and len(frames) > 1:
            left = _fill(frames[-1], c, left)
        if i == 0 and remaining_rows and not left:
            drawn = _draw_schedule(frames[-1], c, remaining_rows, wide=False, caption=caption)
            remaining_rows = remaining_rows[drawn:]
        c.showPage()

    # continuation sheets for the rest of the schedule (full drawing area, wide table)
    guard = 0
    while remaining_rows and guard < 500:
        guard += 1
        _draw_frame(c, sheet)
        c.setFont(bold, 10)
        c.setFillColor(INK)
        c.drawString(ax, sheet.frame[1] + sheet.frame[3] - 6.5 * MM, "Furniture schedule (continued)")
        sheet_marks.append(_draw_title_block(c, sheet, title=title, subtitle=subtitle, space=space, date=date,
                                             scale=scale_text, level="all levels"))
        frame = Frame(ax, ay - 8 * MM, aw, ah + 8 * MM, leftPadding=0, rightPadding=0, topPadding=0,
                      bottomPadding=0)
        drawn = _draw_schedule(frame, c, remaining_rows, wide=True, caption=caption + " (CONTINUED)")
        if drawn == 0:  # a single row taller than the page: stop rather than loop forever
            break
        remaining_rows = remaining_rows[drawn:]
        c.showPage()
    c.save()
    return buf.getvalue()
