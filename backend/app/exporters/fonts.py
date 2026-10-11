"""Font discovery shared by the PDF (reportlab) and PNG (Pillow) renderers.

A Unicode TrueType font is preferred so names such as "Entrance → counter", "Ø90" or "m²" render correctly.
Search order: ``SDT_EXPORT_FONT`` / ``SDT_EXPORT_FONT_BOLD`` environment variables, common system fonts
(DejaVu, Noto, Liberation, Arial, Segoe UI) and finally Bitstream Vera, which ships with reportlab and is
therefore always available. Characters the chosen font cannot draw are replaced with ASCII equivalents.
"""
from __future__ import annotations

import os
import threading
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

_REGULAR = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "{windir}/Fonts/arial.ttf",
    "{windir}/Fonts/segoeui.ttf",
]
_BOLD = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "{windir}/Fonts/arialbd.ttf",
    "{windir}/Fonts/segoeuib.ttf",
]

_ASCII_FALLBACK = {
    "→": "->", "←": "<-", "↔": "<->", "⇒": "=>", "×": "x", "≥": ">=", "≤": "<=", "±": "+/-", "–": "-",
    "—": "-", "…": "...", "²": "2", "³": "3", "Ø": "O", "ø": "o", "·": "-", "•": "-", "“": '"', "”": '"',
    "‘": "'", "’": "'", "°": " deg", "€": "EUR", "✓": "v", "✔": "v", "✗": "x", "✘": "x", "▲": "^", "▼": "v",
    "\u00a0": " ", "\u2009": " ", "\u202f": " ",
}

_lock = threading.Lock()


def _reportlab_dir() -> Path:
    import reportlab

    return Path(reportlab.__file__).resolve().parent / "fonts"


def _expand(path: str) -> Path:
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or "C:/Windows"
    return Path(path.replace("{windir}", windir))


def _first_existing(env_var: str, candidates: list[str], bundled: str) -> Path:
    env = os.environ.get(env_var)
    if env and Path(env).is_file():
        return Path(env)
    for c in candidates:
        p = _expand(c)
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return _reportlab_dir() / bundled


@dataclass(frozen=True)
class FontFiles:
    regular: Path
    bold: Path


@lru_cache(maxsize=1)
def font_files() -> FontFiles:
    return FontFiles(
        regular=_first_existing("SDT_EXPORT_FONT", _REGULAR, "Vera.ttf"),
        bold=_first_existing("SDT_EXPORT_FONT_BOLD", _BOLD, "VeraBd.ttf"),
    )


@lru_cache(maxsize=1)
def _coverage() -> tuple[frozenset[int], frozenset[int]]:
    """Code points supported by the regular and bold fonts (empty set = unknown, assume Latin-1)."""
    from reportlab.pdfbase.ttfonts import TTFont

    out = []
    for i, path in enumerate((font_files().regular, font_files().bold)):
        try:
            out.append(frozenset(TTFont(f"_probe{i}", str(path)).face.charToGlyph.keys()))
        except Exception:  # noqa: BLE001 - unreadable font: fall back to Latin-1 coverage
            out.append(frozenset(range(32, 256)))
    return out[0], out[1]


@lru_cache(maxsize=1)
def pdf_font_names() -> tuple[str, str]:
    """Register the TrueType fonts with reportlab once; returns (regular, bold) font names."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.fonts import addMapping

    with _lock:
        try:
            files = font_files()
            pdfmetrics.registerFont(TTFont("SDTSans", str(files.regular)))
            pdfmetrics.registerFont(TTFont("SDTSans-Bold", str(files.bold)))
            addMapping("SDTSans", 0, 0, "SDTSans")
            addMapping("SDTSans", 1, 0, "SDTSans-Bold")
            addMapping("SDTSans", 0, 1, "SDTSans")
            addMapping("SDTSans", 1, 1, "SDTSans-Bold")
            return "SDTSans", "SDTSans-Bold"
        except Exception:  # noqa: BLE001 - corrupt font file: core fonts still work (Latin-1 only)
            return "Helvetica", "Helvetica-Bold"


@lru_cache(maxsize=64)
def pil_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max(4, int(size))
    files = font_files()
    try:
        return ImageFont.truetype(str(files.bold if bold else files.regular), size)
    except OSError:
        return ImageFont.load_default(size=size)


def safe_text(text: object, bold: bool = False) -> str:
    """Text the chosen font can draw: unsupported characters become ASCII equivalents or ``?``."""
    s = "" if text is None else str(text)
    if not s:
        return s
    cov = _coverage()[1 if bold else 0]
    if pdf_font_names()[0] == "Helvetica":
        cov = frozenset(range(32, 256))
    out: list[str] = []
    for ch in s:
        cp = ord(ch)
        if ch in "\n\t":
            out.append(" " if ch == "\t" else ch)
        elif cp < 32 or 0x7F <= cp < 0xA0:
            continue
        elif cp in cov:
            out.append(ch)
        elif ch in _ASCII_FALLBACK:
            out.append(_ASCII_FALLBACK[ch])
        else:
            decomposed = unicodedata.normalize("NFKD", ch)
            base = "".join(c for c in decomposed if ord(c) in cov and not unicodedata.combining(c))
            out.append(base or "?")
    return "".join(out)
