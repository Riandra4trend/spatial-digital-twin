"""PDF floor-plan import: rasterise a page with PDFium (pypdfium2) for the image importer.

PDFium is not thread-safe, so every call holds a module-level lock. Encrypted, damaged and non-PDF input raise
``ValueError`` with a message that can be shown to the user.
"""
from __future__ import annotations

import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import numpy as np

__all__ = ["MAX_PIXELS", "page_count", "page_size_pt", "pdf_to_image"]

MAX_PIXELS = 150_000_000          # refuse renders larger than this (≈ A0 at 300 dpi)
MIN_DPI, MAX_DPI = 18.0, 1200.0
_LOCK = threading.RLock()


def _check_bytes(data: Any) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ValueError("PDF data must be bytes")
    data = bytes(data)
    if not data.strip():
        raise ValueError("the PDF file is empty")
    if b"%PDF" not in data[:1024]:
        raise ValueError("not a PDF file (missing %PDF header)")
    return data


@contextmanager
def _open(data: Any) -> Iterator[Any]:
    import pypdfium2 as pdfium

    raw = _check_bytes(data)
    with _LOCK:
        try:
            doc = pdfium.PdfDocument(raw)
        except pdfium.PdfiumError as exc:
            msg = str(exc).lower()
            if "password" in msg or "security" in msg:
                raise ValueError("the PDF is password-protected; remove the password and upload it again") from exc
            raise ValueError(f"not a valid PDF file ({exc})") from exc
        except Exception as exc:  # noqa: BLE001 - pdfium may raise other errors on hostile input
            raise ValueError(f"could not open the PDF file ({exc})") from exc
        try:
            yield doc
        finally:
            doc.close()


def page_count(data: bytes) -> int:
    """Number of pages in a PDF."""
    with _open(data) as doc:
        return len(doc)


def _page_index(doc: Any, page: int) -> int:
    n = len(doc)
    if n == 0:
        raise ValueError("the PDF has no pages")
    if not isinstance(page, int) or isinstance(page, bool):
        raise ValueError("page must be an integer")
    idx = page + n if page < 0 else page
    if not 0 <= idx < n:
        raise ValueError(f"page {page} is out of range (the PDF has {n} page{'s' if n != 1 else ''})")
    return idx


def page_size_pt(data: bytes, page: int = 0) -> tuple[float, float]:
    """(width, height) of a page in PDF points (1/72 in), after the page's own rotation."""
    with _open(data) as doc:
        p = doc[_page_index(doc, page)]
        try:
            w, h = p.get_size()
            if p.get_rotation() in (90, 270):
                w, h = h, w
            return float(w), float(h)
        finally:
            p.close()


def pdf_to_image(data: bytes, page: int = 0, dpi: float = 150) -> np.ndarray:
    """Render one page (0-based; negative counts from the end) to an RGB ``uint8`` array of shape (H, W, 3).

    The output is ``ceil(width_pt * dpi / 72)`` by ``ceil(height_pt * dpi / 72)`` pixels on a white background.

    Raises:
        ValueError: invalid / encrypted PDF, page out of range, dpi outside 18–1200 or a render above
            ``MAX_PIXELS``.
    """
    if not isinstance(dpi, (int, float)) or isinstance(dpi, bool) or not math.isfinite(dpi):
        raise ValueError("dpi must be a number")
    if not MIN_DPI <= float(dpi) <= MAX_DPI:
        raise ValueError(f"dpi must be between {MIN_DPI:g} and {MAX_DPI:g}")
    scale = float(dpi) / 72.0
    with _open(data) as doc:
        p = doc[_page_index(doc, page)]
        try:
            w, h = p.get_size()
            if p.get_rotation() in (90, 270):
                w, h = h, w
            px = math.ceil(w * scale) * math.ceil(h * scale)
            if px > MAX_PIXELS:
                raise ValueError(f"rendering at {dpi:g} dpi would produce {px / 1e6:.0f} MP; use a lower dpi")
            bitmap = p.render(scale=scale, fill_color=(255, 255, 255, 255), rev_byteorder=True,
                              may_draw_forms=True, draw_annots=True)
            try:
                arr = np.array(bitmap.to_numpy(), copy=True)
            finally:
                bitmap.close()
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - render failures on damaged pages
            raise ValueError(f"could not render page {page} ({exc})") from exc
        finally:
            p.close()
    if arr.ndim == 2:
        arr = np.repeat(arr[:, :, None], 3, axis=2)
    elif arr.shape[2] == 4:
        arr = arr[:, :, :3]
    return np.ascontiguousarray(arr.astype(np.uint8, copy=False))
