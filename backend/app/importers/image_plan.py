"""Classical computer-vision wall extraction from raster floor plans (PNG / JPEG / rendered PDF pages).

Pipeline (deterministic, no learned model):

1. decode, flatten transparency onto white, convert to grey, downscale to ``max_side``;
2. binarise (Otsu; adaptive thresholding when the page is unevenly lit), invert light-on-dark plans;
3. estimate stroke widths from the distance transform; keep thick dark strokes (walls) with a morphological
   opening sized just above the thin-line width, drop small blobs (text, symbols);
4. detect straight edges with OpenCV's Line Segment Detector when the build provides it, pair parallel edges
   whose interior is solid into centre lines (thickness = edge spacing); otherwise skeletonise and use the
   probabilistic Hough transform on the skeleton (thickness from the distance transform);
5. merge collinear pieces, snap to the dominant orientations (plans are mostly rectilinear), close corners and
   T-junctions;
6. gaps inside straight walls become door / opening candidates (``door`` when thin arc strokes sit next to
   the gap).

Results are in pixel coordinates of the original image (y down). :func:`segments_to_walls` converts them to
layout walls in metres with a known scale (:func:`px_per_m_from_reference`) and an optional similarity
transform (e.g. from :func:`app.geometry.transform.similarity_from_pairs`) that aligns the plan to the scan.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

import cv2
import numpy as np
from pydantic import BaseModel, Field, computed_field

from ..schemas.layout import Opening, Wall
from ._segments import (
    Seg, WallLine, collinear_gaps, dominant_angle, join_corners, merge_collinear, merge_wall_lines, pair_parallel,
    snap_tees,
)

__all__ = [
    "RasterOpening", "RasterPlanResult", "RasterSegment", "extract_walls_from_image", "pixel_to_plan_affine",
    "px_per_m_from_reference", "segments_to_layout", "segments_to_walls",
]

MAX_PIXELS = 150_000_000
MIN_SIDE = 16
SNAP_TOL = math.radians(6.0)


class RasterSegment(BaseModel):
    """Wall centre line in original-image pixels (x right, y down)."""

    x1: float
    y1: float
    x2: float
    y2: float
    thickness_px: float
    confidence: float = Field(ge=0, le=1)

    @property
    def length_px(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


class RasterOpening(BaseModel):
    """A gap in a straight wall: (x1, y1) → (x2, y2) on the wall centre line between two segments."""

    x1: float
    y1: float
    x2: float
    y2: float
    width_px: float
    kind: str = "opening"            # "door" when a swing arc is drawn next to the gap
    confidence: float = Field(ge=0, le=1)
    segments: tuple[int, int]        # indices into ``RasterPlanResult.segments``


class RasterPlanResult(BaseModel):
    width: int
    height: int
    segments: list[RasterSegment] = Field(default_factory=list)
    openings: list[RasterOpening] = Field(default_factory=list)
    dominant_angle: float = 0.0      # radians in [-π/4, π/4): rotation of the plan's main axes
    stroke_px: float | None = None   # typical wall thickness in pixels
    scale: float = 1.0               # processing scale (processed px per original px)
    method: str = "lsd"
    warnings: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def dominant_angle_deg(self) -> float:
        return round(math.degrees(self.dominant_angle), 3)


# --------------------------------------------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------------------------------------------


def _to_gray(image: bytes | bytearray | memoryview | np.ndarray) -> np.ndarray:
    if isinstance(image, (bytes, bytearray, memoryview)):
        buf = np.frombuffer(bytes(image), dtype=np.uint8)
        if buf.size == 0:
            raise ValueError("the image file is empty")
        img = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
        if img is None:
            raise ValueError("not a decodable image (expected PNG, JPEG, TIFF, BMP or WebP)")
        bgr_order = True
    elif isinstance(image, np.ndarray):
        img = image
        bgr_order = False
    else:
        raise ValueError("image must be bytes or a numpy array")
    if img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] not in (1, 3, 4)):
        raise ValueError(f"unsupported image shape {img.shape}")
    h, w = img.shape[:2]
    if min(h, w) < MIN_SIDE:
        raise ValueError(f"image too small ({w}x{h} px)")
    if h * w > MAX_PIXELS:
        raise ValueError(f"image too large ({w}x{h} px); downscale it below {MAX_PIXELS // 1_000_000} MP")
    if img.dtype == np.bool_:
        img = img.astype(np.uint8) * 255
    elif img.dtype == np.uint16:
        img = (img / 257.0).astype(np.uint8)
    elif np.issubdtype(img.dtype, np.floating):
        arr = np.nan_to_num(img.astype(np.float64))
        img = np.clip(arr * (255.0 if arr.max() <= 1.0 else 1.0), 0, 255).astype(np.uint8)
    elif img.dtype != np.uint8:
        img = np.clip(img, 0, 255).astype(np.uint8)
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        rgb = img[:, :, :3].astype(np.float32) * alpha + 255.0 * (1.0 - alpha)
        img = rgb.astype(np.uint8)
    if img.ndim == 3:
        img = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_BGR2GRAY if bgr_order else cv2.COLOR_RGB2GRAY)
    return np.ascontiguousarray(img)


def _binarize(gray: np.ndarray, warnings: list[str]) -> np.ndarray:
    """Foreground (dark ink) = 255."""
    if float(np.median(gray)) < 100:  # light lines on a dark background
        gray = 255 - gray
        warnings.append("light-on-dark plan detected; colours were inverted")
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    _, fg = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    share = float(np.count_nonzero(fg)) / fg.size
    if share > 0.45:
        block = max(15, (min(gray.shape) // 40) | 1)
        fg = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 12)
        warnings.append("uneven background; adaptive thresholding used")
    return fg


def _stroke_stats(fg: np.ndarray) -> tuple[float | None, float]:
    """(wall half-width, thin-line half-width) in pixels from distance-transform ridges."""
    dt = cv2.distanceTransform(fg, cv2.DIST_L2, 5)
    ridge = (dt >= cv2.dilate(dt, np.ones((3, 3), np.uint8)) - 1e-6) & (dt >= 1.0)
    vals = dt[ridge]
    if vals.size == 0:
        return None, 1.0
    thin = vals[vals < 2.0]
    thin_half = float(np.median(thin)) if thin.size else 1.0
    thick = vals[vals >= 2.0]
    if thick.size < max(30, 0.01 * vals.size):
        return None, thin_half
    hist, edges = np.histogram(thick, bins=np.arange(2.0, float(thick.max()) + 1.0, 0.5))
    if hist.size == 0:
        return float(np.median(thick)), thin_half
    k = int(np.argmax(hist))
    return float((edges[k] + edges[k + 1]) / 2), thin_half


def _wall_mask(fg: np.ndarray, half_wall: float, thin_half: float) -> np.ndarray:
    r = int(max(1, min(math.ceil(thin_half + 0.5), max(1, int(half_wall * 0.75)))))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    mask = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    keep = np.zeros(n, dtype=bool)
    min_len = max(4.0 * half_wall, 20.0)
    for i in range(1, n):
        w, h = stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]
        if max(w, h) >= min_len and stats[i, cv2.CC_STAT_AREA] >= 2.0 * half_wall * min_len * 0.5:
            keep[i] = True
    return np.where(keep[labels], 255, 0).astype(np.uint8)


def _sample_fill(mask: np.ndarray, a: np.ndarray, b: np.ndarray, step: float = 2.0) -> float:
    length = float(np.hypot(*(b - a)))
    n = max(3, int(length / step))
    t = np.linspace(0.05, 0.95, n)
    pts = a[None, :] + (b - a)[None, :] * t[:, None]
    xs = np.clip(np.round(pts[:, 0]).astype(int), 0, mask.shape[1] - 1)
    ys = np.clip(np.round(pts[:, 1]).astype(int), 0, mask.shape[0] - 1)
    return float(np.count_nonzero(mask[ys, xs])) / n


# --------------------------------------------------------------------------------------------------------------
# segment detection
# --------------------------------------------------------------------------------------------------------------


def _lsd_lines(mask: np.ndarray, half_wall: float) -> list[WallLine] | None:
    if not hasattr(cv2, "createLineSegmentDetector"):
        return None
    try:
        lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
        detected = lsd.detect(cv2.GaussianBlur(mask, (3, 3), 0))[0]
    except cv2.error:
        return None  # builds without the (re-licensed) LSD implementation raise here
    if detected is None:
        return []
    min_len = max(6.0, 1.5 * half_wall)
    segs = [Seg(float(x1), float(y1), float(x2), float(y2)) for x1, y1, x2, y2 in detected.reshape(-1, 4)
            if math.hypot(x2 - x1, y2 - y1) >= min_len]
    segs = merge_collinear(segs, angle_tol=math.radians(2.0), dist_tol=1.5, gap_tol=2.5)
    wall_w = 2 * half_wall

    def solid_between(a: np.ndarray, b: np.ndarray, t: float) -> bool:
        return _sample_fill(mask, a, b) >= 0.85

    walls, _ = pair_parallel(segs, min_d=max(2.0, 0.35 * wall_w), max_d=2.6 * wall_w + 2.0,
                             angle_tol=math.radians(3.0), min_overlap=max(4.0, half_wall), accept=solid_between)
    return walls


def _hough_lines(mask: np.ndarray, dt: np.ndarray, half_wall: float) -> list[WallLine]:
    from skimage.morphology import skeletonize

    skel = skeletonize(mask > 0).astype(np.uint8) * 255
    found = cv2.HoughLinesP(skel, 1, np.pi / 360, threshold=max(10, int(2 * half_wall)),
                            minLineLength=max(10, int(3 * half_wall)), maxLineGap=max(2, int(half_wall)))
    out: list[WallLine] = []
    if found is None:
        return out
    for x1, y1, x2, y2 in found.reshape(-1, 4):
        a, b = np.array([x1, y1], float), np.array([x2, y2], float)
        length = float(np.hypot(*(b - a)))
        n = max(3, int(length / 2))
        pts = a[None, :] + (b - a)[None, :] * np.linspace(0.1, 0.9, n)[:, None]
        xs = np.clip(np.round(pts[:, 0]).astype(int), 0, dt.shape[1] - 1)
        ys = np.clip(np.round(pts[:, 1]).astype(int), 0, dt.shape[0] - 1)
        vals = dt[ys, xs]
        vals = vals[vals > 0]
        t = float(2 * np.median(vals) - 0.5) if vals.size else 2 * half_wall
        out.append(WallLine(a, b, max(t, 1.0)))
    return out


def _snap_orientation(lines: list[WallLine], theta: float) -> None:
    axes = [theta, theta + math.pi / 2]
    for l in lines:
        d = l.b - l.a
        ang = math.atan2(d[1], d[0])
        for ax in axes:
            diff = (ang - ax + math.pi / 2) % math.pi - math.pi / 2
            if abs(diff) <= SNAP_TOL:
                target = ang - diff
                mid = (l.a + l.b) / 2
                half = float(np.hypot(*d)) / 2
                u = np.array([math.cos(target), math.sin(target)])
                l.a, l.b = mid - u * half, mid + u * half
                break


def _refine_free_ends(lines: Sequence[WallLine], mask: np.ndarray, fixed: set[tuple[int, int]]) -> None:
    """Move free ends (not at corners / junctions) to where the wall stroke really ends.

    Edge detectors stop a few pixels short of stroke ends; walking along the centre line until the mask ends
    restores door-jamb positions to within a pixel.
    """
    h, w = mask.shape

    def inside(p: np.ndarray) -> bool:
        x, y = int(round(p[0])), int(round(p[1]))
        return 0 <= x < w and 0 <= y < h and mask[y, x] > 0

    step = 0.5
    for k, l in enumerate(lines):
        u = l.unit()
        limit = int(max(6.0, 1.5 * l.t) / step)
        for end, sign in ((0, -1.0), (1, 1.0)):
            if (k, end) in fixed:
                continue
            p = l.endpoint(end).copy()
            if inside(p):
                for _ in range(limit):
                    nxt = p + u * sign * step
                    if not inside(nxt):
                        break
                    p = nxt
            else:
                for _ in range(limit):
                    p = p - u * sign * step
                    if inside(p):
                        break
                else:
                    continue
            # the last inside sample is the centre of the last stroke pixel: its outer edge is half a pixel on
            p = p + u * sign * 0.5
            if float(np.hypot(*(p - l.endpoint(1 - end)))) > 1.0:
                l.set_endpoint(end, p)


def _door_evidence(thin: np.ndarray, p: np.ndarray, q: np.ndarray) -> float:
    """Thin-stroke pixels in the squares on both sides of a gap, relative to the gap width."""
    g = float(np.hypot(*(q - p)))
    if g < 2:
        return 0.0
    u = (q - p) / g
    n = np.array([-u[1], u[0]])
    best = 0.0
    for side in (1.0, -1.0):
        corners = np.array([p, q, q + n * side * g, p + n * side * g], dtype=np.float32)
        x0, y0 = np.floor(corners.min(0)).astype(int)
        x1, y1 = np.ceil(corners.max(0)).astype(int)
        x0, y0 = max(x0, 0), max(y0, 0)
        x1, y1 = min(x1, thin.shape[1]), min(y1, thin.shape[0])
        if x1 <= x0 or y1 <= y0:
            continue
        poly_mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.fillConvexPoly(poly_mask, np.round(corners - [x0, y0]).astype(np.int32), 255)
        count = int(np.count_nonzero(thin[y0:y1, x0:x1] & poly_mask))
        best = max(best, count / g)
    return best


# --------------------------------------------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------------------------------------------


def extract_walls_from_image(image: bytes | np.ndarray, *, max_side: int = 2400) -> RasterPlanResult:
    """Detect wall centre lines (pixel coordinates of the original image) in a raster floor plan.

    Args:
        image: encoded image bytes (PNG/JPEG/TIFF/BMP/WebP) or an array (grey, RGB or RGBA; 3-channel arrays are
            treated as RGB, e.g. the output of :func:`app.importers.pdf_import.pdf_to_image`).
        max_side: images are downscaled so the longer side is at most this many pixels for processing.

    Raises:
        ValueError: undecodable, empty, too small or too large images.
    """
    warnings: list[str] = []
    gray = _to_gray(image)
    H0, W0 = gray.shape
    max_side = int(max(64, max_side))
    scale = min(1.0, max_side / max(H0, W0))
    if scale < 1.0:
        gray = cv2.resize(gray, (max(1, round(W0 * scale)), max(1, round(H0 * scale))), interpolation=cv2.INTER_AREA)
    fg = _binarize(gray, warnings)
    result = RasterPlanResult(width=W0, height=H0, scale=scale, warnings=warnings)
    warnings = result.warnings  # pydantic copied the list: keep appending to the result's own list
    if not np.any(fg):
        warnings.append("the image is blank")
        return result
    half_wall, thin_half = _stroke_stats(fg)
    thin_mode = half_wall is None
    if thin_mode:
        warnings.append("no thick wall strokes found; thin line work was used as walls (results are less reliable)")
        half_wall = max(thin_half, 1.0)
        mask = fg
    else:
        mask = _wall_mask(fg, half_wall, thin_half)
    if not np.any(mask):
        warnings.append("no wall-like strokes found")
        return result
    dt = cv2.distanceTransform(mask, cv2.DIST_L2, 5)

    lines = None if thin_mode else _lsd_lines(mask, half_wall)
    method = "lsd"
    if not lines:
        lines = _hough_lines(mask, dt, half_wall)
        method = "hough"
    result.method = method
    if not lines:
        warnings.append("no straight wall segments found")
        return result

    tol = max(1.5, 0.35 * half_wall)
    lines = merge_wall_lines(lines, angle_tol=math.radians(2.0), dist_tol=tol, gap_tol=2.5,
                             thick_tol=max(2.0, half_wall))
    theta = dominant_angle([(l.a, l.b) for l in lines])
    _snap_orientation(lines, theta)
    lines = merge_wall_lines(lines, angle_tol=math.radians(1.0), dist_tol=tol, gap_tol=2.5,
                             thick_tol=max(2.0, half_wall))

    def reach(a: WallLine, b: WallLine) -> float:
        return b.t / 2 + max(3.0, 0.5 * half_wall)

    joined = join_corners(lines, reach=reach, min_angle=math.radians(25), tol=2.0)
    joined |= snap_tees(lines, reach=reach, min_angle=math.radians(25), tol=2.0, skip=joined)
    _refine_free_ends(lines, mask, joined)
    # a through wall broken by a T-junction comes out in two touching pieces: merge them again
    lines = merge_wall_lines(lines, angle_tol=math.radians(1.0), dist_tol=tol, gap_tol=1.0,
                             thick_tol=max(2.0, half_wall))
    min_len = max(8.0, 3.0 * half_wall)
    lines = [l for l in lines if l.length >= min_len]
    lines.sort(key=lambda l: -l.length)

    # confidence: solid coverage along the centre line and length
    for l in lines:
        fill = _sample_fill(mask, l.a, l.b)
        l.conf = float(np.clip(0.4 + 0.6 * fill * min(1.0, l.length / (12 * max(l.t, 1.0))), 0.0, 1.0)) * \
            (0.7 if method == "hough" else 1.0) * (0.6 if thin_mode else 1.0)

    # openings: gaps in straight walls
    thin = cv2.subtract(fg, cv2.dilate(mask, np.ones((3, 3), np.uint8)))
    gaps = collinear_gaps(lines, min_gap=max(1.5 * 2 * half_wall, 8.0),
                          max_gap=min(20 * 2 * half_wall, 0.5 * max(gray.shape)), angle_tol=math.radians(2.0),
                          dist_tol=max(2.0, 0.6 * half_wall), thick_tol=max(2.0, 1.2 * half_wall))
    inv = 1.0 / scale
    for l in lines:
        result.segments.append(RasterSegment(
            x1=round(float(l.a[0]) * inv, 2), y1=round(float(l.a[1]) * inv, 2), x2=round(float(l.b[0]) * inv, 2),
            y2=round(float(l.b[1]) * inv, 2), thickness_px=round(max(l.t, 1.0) * inv, 2),
            confidence=round(l.conf, 3)))
    for g in gaps:
        evidence = _door_evidence(thin, g.p, g.q)
        kind = "door" if evidence >= 0.6 else "opening"
        result.openings.append(RasterOpening(
            x1=round(float(g.p[0]) * inv, 2), y1=round(float(g.p[1]) * inv, 2), x2=round(float(g.q[0]) * inv, 2),
            y2=round(float(g.q[1]) * inv, 2), width_px=round(g.width * inv, 2), kind=kind,
            confidence=0.75 if kind == "door" else 0.5, segments=(g.i, g.j)))
    result.dominant_angle = float(theta)
    # a ridge pixel of a w-pixel stroke sits about (w + 1) / 2 from the background
    result.stroke_px = round(max(2 * half_wall - 1.0, 1.0) * inv, 2) if not thin_mode else None
    return result


def px_per_m_from_reference(p1_px: Sequence[float], p2_px: Sequence[float], metres: float) -> float:
    """Image scale from a reference distance: pixels between two picked points / their true distance (m)."""
    if not (isinstance(metres, (int, float)) and math.isfinite(metres) and metres > 0):
        raise ValueError("the reference distance must be a positive number of metres")
    d = math.dist(tuple(p1_px)[:2], tuple(p2_px)[:2])
    if d < 1e-6:
        raise ValueError("the reference points coincide")
    return d / float(metres)


def pixel_to_plan_affine(height_px: int, px_per_m: float,
                         transform: tuple[float, float, float, float] | None = None
                         ) -> tuple[float, float, float, float, float, float]:
    """Coefficients ``(a, b, c, d, e, f)`` with x = a·u + b·v + c, y = d·u + e·v + f (pixel → plan metres).

    Same mapping as :func:`segments_to_walls` (image y flipped, then the optional similarity transform), in the
    format of ``Layout.underlay.transform`` so the image can be shown under the extracted walls.
    """
    _check_scale(px_per_m)
    k = 1.0 / px_per_m
    s, th, tx, ty = transform if transform is not None else (1.0, 0.0, 0.0, 0.0)
    c, sn = math.cos(th), math.sin(th)
    return (s * c * k, s * sn * k, tx - s * sn * height_px * k,
            s * sn * k, -s * c * k, ty + s * c * height_px * k)


def _check_scale(px_per_m: float) -> None:
    if not (isinstance(px_per_m, (int, float)) and math.isfinite(px_per_m) and px_per_m > 0):
        raise ValueError("px_per_m must be a positive number")


def _to_plan(x: float, y: float, height: int, px_per_m: float,
             transform: tuple[float, float, float, float] | None) -> tuple[float, float]:
    px, py = x / px_per_m, (height - y) / px_per_m
    if transform is None:
        return px, py
    s, th, tx, ty = transform
    c, sn = math.cos(th), math.sin(th)
    return s * (c * px - sn * py) + tx, s * (sn * px + c * py) + ty


def _wall_from(a: tuple[float, float], b: tuple[float, float], thickness: float, conf: float) -> Wall | None:
    thickness = float(min(max(thickness, 0.02), 3.0))
    kind = "partition" if thickness < 0.125 else "wall"
    try:
        return Wall(a=a, b=b, thickness=thickness, kind=kind, source="imported", confidence=round(conf, 3))
    except ValueError:
        return None


def segments_to_walls(result: RasterPlanResult, *, px_per_m: float,
                      transform: tuple[float, float, float, float] | None = None) -> list[Wall]:
    """Pixel segments → layout walls in metres.

    The image y axis points down, so it is flipped (origin at the image's bottom-left corner) to keep the plan
    from being mirrored; ``transform = (scale, rotation, tx, ty)`` is then applied (``p' = s·R·p + t``).
    """
    _check_scale(px_per_m)
    s = transform[0] if transform is not None else 1.0
    if transform is not None and not (math.isfinite(s) and s > 0):
        raise ValueError("transform scale must be positive")
    walls: list[Wall] = []
    for seg in result.segments:
        a = _to_plan(seg.x1, seg.y1, result.height, px_per_m, transform)
        b = _to_plan(seg.x2, seg.y2, result.height, px_per_m, transform)
        w = _wall_from(a, b, seg.thickness_px / px_per_m * s, seg.confidence)
        if w is not None:
            walls.append(w)
    return walls


def segments_to_layout(result: RasterPlanResult, *, px_per_m: float,
                       transform: tuple[float, float, float, float] | None = None
                       ) -> tuple[list[Wall], list[Opening]]:
    """Walls with the detected gaps bridged into openings (one wall per straight run, doors as openings)."""
    _check_scale(px_per_m)
    s = transform[0] if transform is not None else 1.0
    n = len(result.segments)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for op in result.openings:
        i, j = op.segments
        if 0 <= i < n and 0 <= j < n:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri
    groups: dict[int, list[int]] = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(k)
    walls: list[Wall] = []
    owner: dict[int, Wall] = {}
    for members in groups.values():
        pts = np.array([[p for p in ((result.segments[k].x1, result.segments[k].y1),
                                     (result.segments[k].x2, result.segments[k].y2))] for k in members]).reshape(-1, 2)
        ref = max(members, key=lambda k: result.segments[k].length_px)
        r = result.segments[ref]
        u = np.array([r.x2 - r.x1, r.y2 - r.y1])
        u = u / max(float(np.hypot(*u)), 1e-9)
        proj = pts @ u
        nrm = np.array([-u[1], u[0]])
        off = float(np.mean(pts @ nrm))
        lo, hi = float(proj.min()), float(proj.max())
        pa, pb = u * lo + nrm * off, u * hi + nrm * off
        thick = float(np.average([result.segments[k].thickness_px for k in members],
                                 weights=[result.segments[k].length_px for k in members]))
        conf = float(np.mean([result.segments[k].confidence for k in members]))
        w = _wall_from(_to_plan(pa[0], pa[1], result.height, px_per_m, transform),
                       _to_plan(pb[0], pb[1], result.height, px_per_m, transform), thick / px_per_m * s, conf)
        if w is None:
            continue
        walls.append(w)
        for k in members:
            owner[k] = w
    openings: list[Opening] = []
    for op in result.openings:
        w = owner.get(op.segments[0])
        if w is None or owner.get(op.segments[1]) is not w:
            continue
        c = _to_plan((op.x1 + op.x2) / 2, (op.y1 + op.y2) / 2, result.height, px_per_m, transform)
        a, b = np.array(w.a), np.array(w.b)
        u = (b - a) / w.length
        width = min(op.width_px / px_per_m * s, w.length)
        if width <= 0.1:
            continue
        offset = float(np.clip((np.array(c) - a) @ u, width / 2, w.length - width / 2))
        kind = "door" if op.kind == "door" else "opening"
        try:
            openings.append(Opening(wall_id=w.id, kind=kind, offset=offset, width=width,
                                    swing="in" if kind == "door" else "none", source="imported",
                                    confidence=op.confidence))
        except ValueError:
            continue
    return walls, openings
