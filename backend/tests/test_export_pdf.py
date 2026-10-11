"""Plan PDF, option report PDF and PNG thumbnails."""
from __future__ import annotations

import io
from datetime import datetime, timezone

import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

from app.demo_layouts import DEMO_LAYOUTS, cafe_layout, event_layout
from app.exporters.pdf_plan import (
    DISCLAIMER, STANDARD_SCALES, _Sheet, choose_scale, export_plan_pdf, furniture_schedule,
)
from app.exporters.plan_draw import MM, build_plan, render_plan_png
from app.exporters.report_pdf import build_option_report
from app.geometry.evaluate import evaluate_layout
from app.schemas.layout import Layout, LayoutObject, Wall


def pdf_pages(data: bytes) -> list[str]:
    """Text of every page (pypdfium2)."""
    assert data.startswith(b"%PDF")
    doc = pdfium.PdfDocument(data)
    try:
        texts = []
        for i in range(len(doc)):
            page = doc[i]
            tp = page.get_textpage()
            texts.append(tp.get_text_range())
            tp.close()
            page.close()
        return texts
    finally:
        doc.close()


@pytest.mark.parametrize("name", sorted(DEMO_LAYOUTS))
def test_plan_pdf_for_every_demo(name: str) -> None:
    layout = DEMO_LAYOUTS[name]()
    metrics = evaluate_layout(layout)["metrics"]
    data = export_plan_pdf(layout, title=layout.metadata["name"], subtitle="As-built", metrics=metrics)
    pages = pdf_pages(data)
    assert len(pages) >= 1
    text = pages[0]
    assert layout.metadata["name"].split()[0] in text
    assert "Not survey-grade" in text and "SCALE 1:" in text
    assert "FURNITURE SCHEDULE" in text and "LEGEND" in text and "METRICS" in text
    assert "Capacity" in text


def test_cafe_scale_on_a3_is_1_50_or_1_100() -> None:
    layout = cafe_layout()
    drawing = build_plan(layout, show_dimensions=True)
    sheet = _Sheet(420 * MM, 297 * MM, 10 * MM, True)
    _, _, aw, ah = sheet.drawing_area
    denom = choose_scale(drawing.width_m, drawing.height_m, aw, ah, drawing.margins_pt)
    assert denom in (50, 100)
    text = pdf_pages(export_plan_pdf(layout, title="Café"))[0]
    assert f"1:{denom} @ A3" in text


def test_choose_scale() -> None:
    mm = MM
    assert choose_scale(10, 5, 300 * mm, 200 * mm) == 50          # 200 x 100 mm fits, 1:20 would not
    assert choose_scale(10, 5, 600 * mm, 300 * mm) == 20
    assert choose_scale(40, 25, 300 * mm, 200 * mm) == 200
    assert choose_scale(3000, 2000, 300 * mm, 200 * mm) == 10000   # beyond 1:1000: coarser fallback
    assert choose_scale(3100, 2000, 300 * mm, 200 * mm) == 20000
    assert set(STANDARD_SCALES) == {20, 50, 100, 200, 250, 500, 1000}


def test_disclaimer_and_title_block_fields() -> None:
    when = datetime(2026, 10, 5, tzinfo=timezone.utc)
    text = pdf_pages(export_plan_pdf(cafe_layout(), title="Kopi Senja", subtitle="Option B", generated_at=when))[0]
    assert DISCLAIMER.split(".")[0] in text
    assert "2026-10-05" in text and "Option B" in text and "UNITS" in text and "1 of 1" in text


def test_paper_and_orientation() -> None:
    layout = event_layout()
    portrait = export_plan_pdf(layout, title="Ballroom", paper="A4", orientation="portrait")
    doc = pdfium.PdfDocument(portrait)
    w, h = doc[0].get_size()
    assert w < h and w == pytest.approx(210 * MM, abs=1) and h == pytest.approx(297 * MM, abs=1)
    doc.close()
    landscape = pdfium.PdfDocument(export_plan_pdf(layout, title="Ballroom", paper="a1"))
    w, h = landscape[0].get_size()
    assert w == pytest.approx(841 * MM, abs=1) and h == pytest.approx(594 * MM, abs=1)
    landscape.close()
    with pytest.raises(ValueError):
        export_plan_pdf(layout, title="x", paper="B7")
    with pytest.raises(ValueError):
        export_plan_pdf(layout, title="x", orientation="sideways")


def test_long_schedule_continues_on_more_sheets() -> None:
    walls = [Wall(id="a", a=(0, 0), b=(30, 0)), Wall(id="b", a=(30, 0), b=(30, 20)),
             Wall(id="c", a=(30, 20), b=(0, 20)), Wall(id="d", a=(0, 20), b=(0, 0))]
    objects = [LayoutObject(category="other", label=f"Custom item {k}", position=(1 + (k % 14) * 2, 1 + (k // 14) * 2),
                            size=(0.5 + k * 0.01, 0.5, 1.0)) for k in range(120)]
    layout = Layout(walls=walls, objects=objects)
    rows = furniture_schedule(layout)
    assert len(rows) == 120 and rows[0].tag == "A" and rows[26].tag == "AA"
    pages = pdf_pages(export_plan_pdf(layout, title="Big schedule", paper="A4"))
    assert len(pages) >= 2
    assert "FURNITURE SCHEDULE (CONTINUED)" in pages[1]
    assert f"1 of {len(pages)}" in pages[0] and f"{len(pages)} of {len(pages)}" in pages[-1]
    combined = "\n".join(pages)
    assert all(f"Custom item {k}" in combined for k in (0, 57, 119))


def test_multi_level_layout_gets_one_sheet_per_level() -> None:
    from app.schemas.layout import Level

    layout = Layout(levels=[Level(id="L0"), Level(id="L1", name="Mezzanine", elevation=3.5)],
                    walls=[Wall(id="a", a=(0, 0), b=(8, 0)), Wall(id="b", level="L1", a=(0, 0), b=(8, 0))])
    pages = pdf_pages(export_plan_pdf(layout, title="Two levels"))
    assert len(pages) == 2 and "Mezzanine" in pages[1]


def _options() -> list[dict]:
    a, b = cafe_layout(), cafe_layout()
    b.objects.append(LayoutObject(id="extra", category="table", library_id="cafe.table_4top_set",
                                  position=(6.6, 3.8), size=(1.7, 1.7, 0.75), seats=4))
    ea, eb = evaluate_layout(a), evaluate_layout(b)
    shot = render_plan_png(a, 400)
    return [
        dict(name="Baseline", status="approved", layout=a, metrics=ea["metrics"], violations=ea["violations"],
             images=[shot], comments=[{"author": "Rina", "body": "Keep the queue clear → good",
                                       "created_at": "2026-10-01T10:00:00Z"}],
             votes={"up": 3, "down": 0}, decision={"status": "approved", "by": "Budi", "note": "Go with it"}),
        dict(name="More seats", status="rejected", layout=b, metrics=eb["metrics"],
             violations=[{"severity": "error", "rule": "aisle", "message": "Aisle between tables is 0.60 m"}],
             images=[b"not an image"], comments=[], votes={"up": 1, "down": 2}),
    ]


def test_option_report_pages_and_content() -> None:
    data = build_option_report(space_name="Kopi Senja café", options=_options(), comparison=None,
                               summary_text=None, generated_by="Rina (planner)")
    pages = pdf_pages(data)
    assert len(pages) >= 4  # cover, summary + comparison, one section per option
    text = "\n".join(pages)
    for needle in ("Layout options report", "Executive summary", "Comparison", "Baseline", "More seats",
                   "Capacity (persons)", "Free floor area", "Walk: Entrance", "Top violations",
                   "Aisle between tables", "Rina", "Approved by Budi", "1 screenshot(s) could not be read"):
        assert needle in text, needle
    assert "Page 2 of" in pages[1]


def test_report_with_markdown_summary_and_external_comparison() -> None:
    options = _options() + [dict(name="Empty option")]
    summary = "# Recommendation\nPick **Baseline**: it keeps *all* aisles wide.\n\n- 32 seats\n- no violations"
    comparison = [{"metric": "Capacity", "values": [32, 36, None], "prefer": "max"},
                  {"label": "Cost", "values": {"Baseline": "Rp 10 jt", "More seats": "Rp 12 jt"}}]
    text = "\n".join(pdf_pages(build_option_report(space_name="Hall", options=options, comparison=comparison,
                                                   summary_text=summary)))
    assert "Recommendation" in text and "Pick Baseline" in text and "32 seats" in text
    assert "Rp 12 jt" in text and "Empty option" in text and "Plan not available" in text


def test_report_requires_options() -> None:
    with pytest.raises(ValueError):
        build_option_report(space_name="x", options=[], comparison=None, summary_text=None, generated_by=None)


def test_render_plan_png() -> None:
    layout = cafe_layout()
    png = render_plan_png(layout, width_px=1600, highlight_ids=[layout.objects[0].id])
    assert png.startswith(b"\x89PNG")
    img = Image.open(io.BytesIO(png))
    assert img.width == 1600 and 800 < img.height < 1600
    rgb = np.asarray(img.convert("RGB")).reshape(-1, 3).astype(int)
    orange = (rgb[:, 0] > 230) & (rgb[:, 1] > 90) & (rgb[:, 1] < 130) & (rgb[:, 2] < 40)
    assert orange.any()  # the highlighted object's outline
    small = Image.open(io.BytesIO(render_plan_png(Layout(), width_px=200)))
    assert small.width == 200
