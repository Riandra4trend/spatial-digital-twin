"""Raster floor-plan extraction (classical CV) and PDF page rendering."""
from __future__ import annotations

import io
import math

import cv2
import numpy as np
import pytest
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

from app.importers.image_plan import (
    RasterPlanResult, RasterSegment, extract_walls_from_image, pixel_to_plan_affine, px_per_m_from_reference,
    segments_to_layout, segments_to_walls,
)
from app.importers.pdf_import import page_count, page_size_pt, pdf_to_image

# Ground truth of the synthetic plan in pixel coordinates (pixel centres at integers): a room whose 12 px walls
# are centred on x = 99.5 / 699.5 and y = 99.5 / 499.5, an 80 px door gap in the bottom wall and an 8 px
# partition ending in a T on the top wall. Walls are drawn as filled rectangles (square ends) so the ends are exact.
TRUE_WALLS = [
    ((99.5, 99.5), (699.5, 99.5)),     # top (continuous: the partition meets it in a T)
    ((699.5, 99.5), (699.5, 499.5)),   # right
    ((99.5, 499.5), (99.5, 99.5)),     # left
    ((99.5, 499.5), (349.5, 499.5)),   # bottom, left of the door
    ((429.5, 499.5), (699.5, 499.5)),  # bottom, right of the door
    ((399.5, 99.5), (399.5, 299.5)),   # partition
]
DOOR_GAP = ((349.5, 499.5), (429.5, 499.5))


def synthetic_plan(*, rotate_deg: float = 0.0, with_clutter: bool = True) -> np.ndarray:
    img = np.full((600, 800, 3), 255, np.uint8)
    black = (0, 0, 0)
    for x0, y0, x1, y1 in ((94, 94, 705, 105), (94, 494, 349, 505), (430, 494, 705, 505),  # top, bottom (gap)
                           (94, 94, 105, 505), (694, 94, 705, 505),                        # left, right
                           (396, 94, 403, 299)):                                           # partition 8 px
        cv2.rectangle(img, (x0, y0), (x1, y1), black, -1)
    if with_clutter:
        cv2.ellipse(img, (350, 494), (80, 80), 0, -90, 0, (0, 0, 0), 2)  # door swing (thin)
        cv2.line(img, (350, 494), (350, 414), (0, 0, 0), 2)              # door leaf (thin)
        cv2.putText(img, "KITCHEN", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
        cv2.putText(img, "LIVING 24 m2", (450, 400), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
        cv2.rectangle(img, (520, 150), (620, 210), (0, 0, 0), 1)       # furniture outline (thin)
        cv2.line(img, (100, 560), (700, 560), (0, 0, 0), 1)            # dimension line (thin)
    if rotate_deg:
        m = cv2.getRotationMatrix2D((400, 300), rotate_deg, 1.0)
        img = cv2.warpAffine(img, m, (800, 600), borderValue=(255, 255, 255))
    return img


def png_bytes(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def matches(seg: RasterSegment, a: tuple[float, float], b: tuple[float, float], tol: float) -> bool:
    p, q = np.array([seg.x1, seg.y1]), np.array([seg.x2, seg.y2])
    a_, b_ = np.array(a, float), np.array(b, float)
    return (np.linalg.norm(p - a_) <= tol and np.linalg.norm(q - b_) <= tol) or \
        (np.linalg.norm(p - b_) <= tol and np.linalg.norm(q - a_) <= tol)


def test_walls_found_within_4_px_and_door_gap() -> None:
    result = extract_walls_from_image(png_bytes(synthetic_plan()))
    assert isinstance(result, RasterPlanResult)
    assert (result.width, result.height) == (800, 600)
    assert result.method in ("lsd", "hough")
    for a, b in TRUE_WALLS:
        assert any(matches(s, a, b, 4.0) for s in result.segments), f"wall {a}->{b} not found"
    assert len(result.segments) == len(TRUE_WALLS)  # text, furniture and dimension lines are ignored
    outer = [s for s in result.segments if not matches(s, *TRUE_WALLS[5], 4.0)]
    assert all(abs(s.thickness_px - 12) <= 2 for s in outer)
    part = next(s for s in result.segments if matches(s, *TRUE_WALLS[5], 4.0))
    assert abs(part.thickness_px - 8) <= 2
    assert abs(result.stroke_px - 12) <= 2.5
    assert abs(result.dominant_angle_deg) < 0.5
    doors = [o for o in result.openings if
             min(np.hypot(o.x1 - DOOR_GAP[0][0], o.y1 - DOOR_GAP[0][1]),
                 np.hypot(o.x2 - DOOR_GAP[0][0], o.y2 - DOOR_GAP[0][1])) <= 4 and
             min(np.hypot(o.x1 - DOOR_GAP[1][0], o.y1 - DOOR_GAP[1][1]),
                 np.hypot(o.x2 - DOOR_GAP[1][0], o.y2 - DOOR_GAP[1][1])) <= 4]
    assert len(doors) == 1
    assert doors[0].kind == "door" and abs(doors[0].width_px - 80) <= 4


def test_gap_without_swing_is_an_opening_and_arrays_are_accepted() -> None:
    img = synthetic_plan(with_clutter=False)
    rgba = np.dstack([img[:, :, ::-1], np.full(img.shape[:2], 255, np.uint8)])  # RGB + alpha array input
    result = extract_walls_from_image(rgba)
    assert len(result.segments) == len(TRUE_WALLS)
    assert [o.kind for o in result.openings] == ["opening"]


def test_rotated_plan_reports_the_dominant_angle() -> None:
    result = extract_walls_from_image(png_bytes(synthetic_plan(rotate_deg=10.0, with_clutter=False)))
    # image y points down, so a counter-clockwise rotation of the picture is clockwise in pixel coordinates
    assert abs(abs(result.dominant_angle_deg) - 10.0) < 0.5
    assert len(result.segments) >= 5


def test_downscaled_processing_reports_original_pixels() -> None:
    big = cv2.resize(synthetic_plan(), (1600, 1200), interpolation=cv2.INTER_NEAREST)
    result = extract_walls_from_image(png_bytes(big), max_side=800)
    assert result.scale == pytest.approx(0.5) and (result.width, result.height) == (1600, 1200)
    for a, b in TRUE_WALLS:
        a2, b2 = (a[0] * 2, a[1] * 2), (b[0] * 2, b[1] * 2)
        assert any(matches(s, a2, b2, 8.0) for s in result.segments)


def test_light_on_dark_plans_are_inverted() -> None:
    result = extract_walls_from_image(png_bytes(255 - synthetic_plan()))
    assert any("inverted" in w for w in result.warnings)
    assert len(result.segments) == len(TRUE_WALLS)


def test_segments_to_walls_flips_y_and_applies_transform() -> None:
    result = extract_walls_from_image(png_bytes(synthetic_plan()))
    walls = segments_to_walls(result, px_per_m=50.0)
    assert len(walls) == len(result.segments)
    top = max(walls, key=lambda w: (w.a[1] + w.b[1]) / 2)
    assert top.length == pytest.approx(12.0, abs=0.1)          # 600 px / 50 px per m
    assert top.a[1] == pytest.approx((600 - 100) / 50, abs=0.1)  # image row 100 -> y = 10 m (not mirrored)
    assert all(w.source == "imported" and 0 < w.thickness < 0.3 for w in walls)
    # similarity transform (scale 2, 90° rotation, shift) is applied after the pixel -> metre conversion
    t = (2.0, math.pi / 2, 100.0, -50.0)
    moved = segments_to_walls(result, px_per_m=50.0, transform=t)
    for w0, w1 in zip(walls, moved):
        for p0, p1 in ((w0.a, w1.a), (w0.b, w1.b)):
            assert p1 == pytest.approx((-2 * p0[1] + 100.0, 2 * p0[0] - 50.0), abs=1e-6)
        assert w1.thickness == pytest.approx(2 * w0.thickness)
    # the underlay affine maps pixels exactly like segments_to_walls
    a, b, c, d, e, f = pixel_to_plan_affine(result.height, 50.0, t)
    seg = result.segments[0]
    assert (a * seg.x1 + b * seg.y1 + c, d * seg.x1 + e * seg.y1 + f) == pytest.approx(moved[0].a, abs=1e-6)


def test_segments_to_layout_bridges_door_gaps() -> None:
    result = extract_walls_from_image(png_bytes(synthetic_plan()))
    walls, openings = segments_to_layout(result, px_per_m=50.0)
    assert len(walls) == len(TRUE_WALLS) - 1  # the bottom wall is one wall with a door
    assert len(openings) == 1
    op = openings[0]
    wall = next(w for w in walls if w.id == op.wall_id)
    assert wall.length == pytest.approx(12.0, abs=0.1)
    assert op.kind == "door" and op.width == pytest.approx(80 / 50, abs=0.08)
    centre_x = wall.a[0] + (wall.b[0] - wall.a[0]) / wall.length * op.offset
    assert centre_x == pytest.approx(390 / 50, abs=0.1)


def test_reference_scale() -> None:
    assert px_per_m_from_reference((10, 10), (110, 10), 2.0) == pytest.approx(50.0)
    assert px_per_m_from_reference([0, 0], [30, 40], 0.5) == pytest.approx(100.0)
    with pytest.raises(ValueError):
        px_per_m_from_reference((1, 1), (1, 1), 2.0)
    with pytest.raises(ValueError):
        px_per_m_from_reference((0, 0), (1, 1), 0.0)
    with pytest.raises(ValueError):
        segments_to_walls(RasterPlanResult(width=10, height=10), px_per_m=0)


@pytest.mark.parametrize("data", [b"", b"definitely not an image", b"\x89PNG\r\n\x1a\n" + bytes(20)])
def test_bad_images_raise(data: bytes) -> None:
    with pytest.raises(ValueError):
        extract_walls_from_image(data)


def test_tiny_and_blank_images() -> None:
    with pytest.raises(ValueError):
        extract_walls_from_image(np.zeros((8, 8), np.uint8))
    with pytest.raises(ValueError):
        extract_walls_from_image(np.zeros((64, 64, 2), np.uint8))
    blank = extract_walls_from_image(np.full((200, 300), 255, np.uint8))
    assert blank.segments == [] and blank.warnings


# ------------------------------------------------------------------------------------------------------------
# PDF
# ------------------------------------------------------------------------------------------------------------


def make_pdf(pages: int = 2, encrypt: str | None = None) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(A4), encrypt=encrypt)
    c.setLineWidth(6)
    c.rect(100, 100, 600, 380)
    c.line(400, 100, 400, 300)
    for k in range(1, pages):
        c.showPage()
        c.drawString(100, 100, f"page {k + 1}")
    c.showPage()
    c.save()
    return buf.getvalue()


def test_pdf_page_renders_at_the_requested_dpi() -> None:
    data = make_pdf()
    assert page_count(data) == 2
    w_pt, h_pt = page_size_pt(data)
    assert (w_pt, h_pt) == pytest.approx(landscape(A4), abs=0.01)
    for dpi in (72, 150):
        img = pdf_to_image(data, page=0, dpi=dpi)
        assert img.dtype == np.uint8 and img.shape == (math.ceil(h_pt * dpi / 72), math.ceil(w_pt * dpi / 72), 3)
    last = pdf_to_image(data, page=-1, dpi=50)
    assert last.shape[2] == 3 and last.mean() > 240  # mostly white page with a little text


def test_rendered_pdf_walls_are_extracted() -> None:
    img = pdf_to_image(make_pdf(1), dpi=150)
    result = extract_walls_from_image(img)
    k = 150 / 72
    h = img.shape[0]
    expected = [((100 * k, h - 100 * k), (700 * k, h - 100 * k)), ((100 * k, h - 480 * k), (700 * k, h - 480 * k)),
                ((400 * k, h - 100 * k), (400 * k, h - 300 * k))]
    for a, b in expected:
        assert any(matches(s, a, b, 4.0) for s in result.segments)
    assert all(abs(s.thickness_px - 6 * k) <= 2 for s in result.segments)


def test_pdf_errors() -> None:
    with pytest.raises(ValueError, match="empty"):
        page_count(b"")
    with pytest.raises(ValueError, match="not a PDF"):
        pdf_to_image(b"GIF89a....")
    with pytest.raises(ValueError):
        page_count(b"%PDF-1.7\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF")
    with pytest.raises(ValueError, match="password"):
        pdf_to_image(make_pdf(1, encrypt="secret"))
    data = make_pdf(1)
    with pytest.raises(ValueError, match="out of range"):
        pdf_to_image(data, page=3)
    with pytest.raises(ValueError, match="dpi"):
        pdf_to_image(data, dpi=5000)
