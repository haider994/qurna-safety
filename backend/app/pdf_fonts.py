"""Arabic-aware font registration for reportlab.

Reportlab's built-in Helvetica/Times PDF fonts do NOT contain any Arabic
glyphs, so any Arabic string ends up rendered as black squares (".notdef"
glyph). To get proper Arabic rendering we have to:

  1. Register a TTF that *does* contain Arabic glyphs. We bundle
     NotoNaskhArabic-Regular.ttf and NotoNaskhArabic-Bold.ttf under
     app/fonts/. Noto Naskh Arabic covers Arabic *and* basic Latin, so a
     single font family can be used for mixed-script documents.

  2. Shape the Arabic text. Arabic glyphs have positional forms (isolated /
     initial / medial / final) and the visual order is right-to-left.
     `arabic_reshaper` joins letters into their correct positional form and
     `bidi.algorithm.get_display` re-orders Arabic+Latin runs for visual
     display. This step is only needed for text that contains Arabic.

The helpers in this module are safe to import even when the fonts are
missing (the registration is idempotent and falls back to Helvetica).
"""
from __future__ import annotations

import os
from typing import Tuple

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# Fallback names used when registration fails.
_DEFAULT_REGULAR = "Helvetica"
_DEFAULT_BOLD = "Helvetica-Bold"

# Names we register the bundled TTFs under (any non-clashing string is fine).
ARABIC_REGULAR = "NotoNaskhArabic"
ARABIC_BOLD = "NotoNaskhArabic-Bold"

_FONT_DIR = os.path.join(os.path.dirname(__file__), "fonts")


def _try_register(name: str, file_name: str) -> bool:
    path = os.path.join(_FONT_DIR, file_name)
    if not os.path.exists(path):
        return False
    try:
        # Re-registering the same name silently overwrites, which is fine.
        pdfmetrics.registerFont(TTFont(name, path))
        return True
    except Exception:  # pragma: no cover - reportlab raises a vanilla Exception
        return False


def ensure_arabic_fonts() -> Tuple[str, str]:
    """Register the bundled Noto Naskh Arabic fonts if available.

    Returns the (regular, bold) font names that should be used in
    ParagraphStyle / TableStyle. Falls back to ``Helvetica`` if the TTF
    files are not present on disk (e.g. in a stripped container).
    """
    ok_reg = _try_register(ARABIC_REGULAR, "NotoNaskhArabic-Regular.ttf")
    ok_bold = _try_register(ARABIC_BOLD, "NotoNaskhArabic-Bold.ttf")
    return (
        ARABIC_REGULAR if ok_reg else _DEFAULT_REGULAR,
        ARABIC_BOLD if ok_bold else _DEFAULT_BOLD,
    )


def shape_arabic(text: str | None) -> str:
    """Shape an Arabic / mixed string for visual rendering in a PDF.

    `arabic_reshaper` joins the Arabic letters into their correct positional
    forms; `python-bidi` then re-orders the resulting characters from logical
    to visual order so reportlab (which writes left-to-right) draws them
    correctly. Pure-ASCII text is returned unchanged so this is safe to call
    on every cell.
    """
    if not text:
        return ""
    s = str(text)
    # Cheap check: only run the reshape pipeline if the string actually has
    # Arabic codepoints. Avoids importing bidi for every plain-English label.
    if not any("\u0600" <= ch <= "\u06FF" for ch in s):
        return s
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display

        reshaped = arabic_reshaper.reshape(s)
        return get_display(reshaped)
    except Exception:
        # If the libs are missing for any reason, return the original text
        # rather than crash the report.
        return s


def ar(text: str | None) -> str:
    """Short alias for `shape_arabic` to keep call-sites readable."""
    return shape_arabic(text)
