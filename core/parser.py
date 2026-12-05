"""Stage 1a: Layout-aware PDF & CSV parser (core/parser.py).

Uses PyMuPDF (fitz) get_text("dict") when available for text spans (font size,
color, bbox) and pdfplumber for table extraction (ACORD 25 grids, OSHA 300A
tables), converted to markdown rows with row IDs. Falls back to pdfplumber
word/char extraction when PyMuPDF is not installed.

Triggers core/ocr.py when a page has < 50 extractable characters.
Runs core/injection_scan.py on every page.
"""
from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

import pdfplumber

from core.classifier import classify_packet
from core.injection_scan import scan_page_spans
from core.ocr import needs_ocr, ocr_pdf_page
from schemas import Finding, PageSpan, TableBlock, TextSpan

try:
    import fitz as _fitz
except ImportError:
    _fitz = None

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_PAGES = 80


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _tables_to_blocks(raw_tables: list[list[list[str | None]]]) -> list[TableBlock]:
    blocks: list[TableBlock] = []
    for t_idx, table in enumerate(raw_tables, 1):
        clean_rows: list[list[str]] = []
        md_lines: list[str] = []
        for row in table:
            cells = [" ".join(str(c or "").split()) for c in row]
            if not any(cells):
                continue
            clean_rows.append(cells)
            md_lines.append("| " + " | ".join(cells) + " |")
        if clean_rows:
            blocks.append(TableBlock(
                table_id=f"T{t_idx}",
                rows=clean_rows,
                markdown="\n".join(md_lines),
            ))
    return blocks


def _extract_spans_fitz(pdf_path: Path, page_no: int) -> tuple[list[TextSpan], float, float]:
    spans: list[TextSpan] = []
    width, height = 612.0, 792.0
    if _fitz is None:
        return spans, width, height
    doc = _fitz.open(str(pdf_path))
    page = doc[page_no - 1]
    width, height = float(page.rect.width), float(page.rect.height)
    d = page.get_text("dict")
    for block in d.get("blocks", []):
        for line in block.get("lines", []):
            line_text_parts: list[str] = []
            for sp in line.get("spans", []):
                txt = sp.get("text", "")
                if not txt.strip():
                    continue
                spans.append(TextSpan(
                    text=txt,
                    bbox=[round(float(x), 2) for x in sp.get("bbox", [0, 0, 0, 0])],
                    font_size=float(sp.get("size", 10.0)),
                    color=int(sp.get("color", 0)),
                    render_mode=int(sp.get("flags", 0)) & 0x0,  # fitz render mode via flags if needed
                ))
                line_text_parts.append(txt)
    return spans, width, height


def parse_file(file_path: str | Path, doc_id: str | None = None) -> tuple[list[PageSpan], list[Finding]]:
    """Parse a PDF or CSV file into PageSpans + any integrity findings."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name} exceeds max size")

    file_hash = sha256_file(path)
    d_id = doc_id or f"{path.stem}_{file_hash[:8]}"
    ext = path.suffix.lower()

    pages: list[PageSpan] = []
    integrity_findings: list[Finding] = []

    if ext == ".csv":
        raw = path.read_text(encoding="utf-8-sig")
        rows = list(csv.reader(io.StringIO(raw)))
        text_lines = [" | ".join(c.strip() for c in r) for r in rows if any(c.strip() for c in r)]
        ps = PageSpan(
            doc_id=d_id,
            filename=path.name,
            page_no=1,
            text="\n".join(text_lines),
            tables=_tables_to_blocks([rows]) if rows else [],
            sha256=file_hash,
        )
        ps, fnds = scan_page_spans(ps)
        pages.append(ps)
        integrity_findings.extend(fnds)
        return classify_packet(pages), integrity_findings

    if ext != ".pdf":
        raise ValueError(f"Unsupported file extension: {ext}")

    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise ValueError(f"{path.name} exceeds {MAX_PAGES} pages")

        for i, p_plumber in enumerate(pdf.pages, 1):
            try:
                text = p_plumber.extract_text(layout=True) or ""
            except Exception:
                text = p_plumber.extract_text() or ""
            raw_tables = p_plumber.extract_tables() or []
            table_blocks = _tables_to_blocks(raw_tables)
            width = float(p_plumber.width or 612.0)
            height = float(p_plumber.height or 792.0)

            spans: list[TextSpan] = []
            if _fitz is not None:
                spans, width, height = _extract_spans_fitz(path, i)
            else:
                # Build approximate spans from pdfplumber words (includes bbox & size)
                try:
                    words = p_plumber.extract_words(extra_attrs=["size", "non_stroking_color"]) or []
                    for w in words:
                        col = w.get("non_stroking_color")
                        rgb_int = 0
                        if isinstance(col, (list, tuple)) and len(col) == 3:
                            rgb_int = (int(col[0] * 255) << 16) | (int(col[1] * 255) << 8) | int(col[2] * 255)
                        spans.append(TextSpan(
                            text=w.get("text", ""),
                            bbox=[round(float(w["x0"]), 2), round(float(w["top"]), 2),
                                  round(float(w["x1"]), 2), round(float(w["bottom"]), 2)],
                            font_size=float(w.get("size", 10.0)),
                            color=rgb_int,
                        ))
                except Exception:
                    pass

            is_ocr = False
            ocr_conf = 1.0
            if needs_ocr(text):
                ocr_txt, conf = ocr_pdf_page(path, i)
                if ocr_txt.strip():
                    text = ocr_txt
                    is_ocr = True
                    ocr_conf = conf

            # Append table markdown if not already represented
            if table_blocks:
                md_all = "\n".join(tb.markdown for tb in table_blocks)
                if md_all and md_all not in text:
                    text = text + "\n" + md_all

            ps = PageSpan(
                doc_id=d_id,
                filename=path.name,
                page_no=i,
                text=text,
                spans=spans,
                tables=table_blocks,
                is_ocr=is_ocr,
                ocr_conf=ocr_conf,
                sha256=file_hash,
                width=width,
                height=height,
            )
            ps, fnds = scan_page_spans(ps)
            pages.append(ps)
            integrity_findings.extend(fnds)

    return classify_packet(pages), integrity_findings


def ingest_packet(file_paths: list[str | Path]) -> tuple[list[PageSpan], list[Finding], str]:
    """Ingest a list of files into classified PageSpans, integrity findings, and packet SHA-256."""
    all_pages: list[PageSpan] = []
    all_integrity: list[Finding] = []
    hashes: list[str] = []

    for fp in file_paths:
        p = Path(fp)
        if not p.is_file():
            continue
        pages, fnds = parse_file(p)
        all_pages.extend(pages)
        all_integrity.extend(fnds)
        if pages:
            hashes.append(pages[0].sha256)

    packet_hash = hashlib.sha256("|".join(sorted(hashes)).encode("utf-8")).hexdigest()[:16]
    return all_pages, all_integrity, packet_hash
