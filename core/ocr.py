"""Stage 1b: Local OCR fallback (core/ocr.py).

If a page has < ~50 extractable characters or a high garbage-character ratio,
render at 300 dpi and run Tesseract locally. Returns (text, mean_word_conf).
Degrades gracefully if pytesseract or PyMuPDF is not installed.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

try:
    import fitz as _fitz
except ImportError:
    _fitz = None

try:
    import pytesseract
    from PIL import Image
    _HAS_OCR = True
except ImportError:
    pytesseract = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    _HAS_OCR = False


def needs_ocr(text: str, min_chars: int = 50, max_garbage_ratio: float = 0.35) -> bool:
    """True if page text is too sparse or has too many non-printable/garbage characters."""
    stripped = text.strip()
    if len(stripped) < min_chars:
        return True
    non_ascii_or_ctrl = len(re.findall(r"[^\x20-\x7E\n\r\t]", stripped))
    if non_ascii_or_ctrl / max(1, len(stripped)) > max_garbage_ratio:
        return True
    return False


def ocr_pdf_page(pdf_path: str | Path, page_no: int, dpi: int = 300) -> tuple[str, float]:
    """Render *page_no* (1-based) at *dpi* and run Tesseract. Returns (text, conf 0..1)."""
    if not _HAS_OCR or _fitz is None:
        return "", 0.0
    try:
        doc = _fitz.open(str(pdf_path))
        page = doc[page_no - 1]
        pix = page.get_pixmap(dpi=dpi)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        words: list[str] = []
        confs: list[float] = []
        for w, c in zip(data.get("text", []), data.get("conf", [])):
            w_clean = str(w).strip()
            if w_clean:
                words.append(w_clean)
                try:
                    c_val = float(c)
                    if c_val >= 0:
                        confs.append(c_val / 100.0)
                except (TypeError, ValueError):
                    pass
        mean_conf = sum(confs) / len(confs) if confs else 0.5
        return " ".join(words), round(mean_conf, 4)
    except Exception:
        return "", 0.0
