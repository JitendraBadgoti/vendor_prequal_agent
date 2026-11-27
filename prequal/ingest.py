"""Turn a vendor folder (PDF and CSV files) into page-addressable text."""
import csv
import io
from pathlib import Path

import pdfplumber

from .models import Document, Page

SUPPORTED = {".pdf", ".csv"}
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_PAGES = 60
MAX_FILES = 40

# Checked in order against the first lines of page 1 (never the file name).
DOC_TYPES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("solvency", "Bank solvency certificate", ("solvency certificate",)),
    ("insurance", "Insurance certificate", ("certificate of insurance", "insurance certificate", "liability insurance")),
    ("safety", "Safety audit report", ("safety audit", "safety performance", "iso 45001")),
    ("legal", "Legal affidavit", ("affidavit", "litigation declaration", "legal declaration")),
    ("financial", "Financial statement", ("financial statement", "financial summary", "balance sheet")),
    ("license", "Licence / registration", ("contractor licence", "contractor license", "trade license", "trade licence", "certificate of registration")),
)
MANDATORY = {key: label for key, label, _ in DOC_TYPES}


def classify(pages: list[Page]) -> str:
    head = " ".join(pages[0].text.split("\n")[:8]).lower() if pages else ""
    for key, _, markers in DOC_TYPES:
        if any(marker in head for marker in markers):
            return key
    return "unknown"


def _read_pdf(path: Path) -> list[Page]:
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise ValueError(f"has more than {MAX_PAGES} pages")
        return [Page(number=i, text=p.extract_text() or "") for i, p in enumerate(pdf.pages, 1)]


def _read_csv(path: Path) -> list[Page]:
    raw = path.read_text(encoding="utf-8-sig")
    rows = csv.reader(io.StringIO(raw))
    # " | " keeps cell boundaries distinct from thousands separators inside values.
    return [Page(number=1, text="\n".join(" | ".join(c.strip() for c in row) for row in rows))]


def load_packet(folder: Path) -> tuple[list[Document], list[str]]:
    """Return readable documents plus a warning for everything that could not be read."""
    if not folder.is_dir():
        raise FileNotFoundError(f"Vendor folder not found: {folder}")
    documents: list[Document] = []
    warnings: list[str] = []
    files = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
    if len(files) > MAX_FILES:
        raise ValueError(f"Vendor folder has more than {MAX_FILES} files")
    for path in files:
        if path.is_symlink():
            warnings.append(f"{path.name}: skipped because it is a symbolic link.")
            continue
        if path.suffix.lower() not in SUPPORTED:
            warnings.append(f"{path.name}: unsupported file type, not evaluated.")
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            warnings.append(f"{path.name}: larger than 15 MB, not evaluated.")
            continue
        try:
            pages = _read_pdf(path) if path.suffix.lower() == ".pdf" else _read_csv(path)
        except Exception as exc:  # a corrupt vendor file must not stop the evaluation
            warnings.append(f"{path.name}: could not be read ({exc.__class__.__name__}).")
            continue
        empty = [p.number for p in pages if not p.text.strip()]
        if empty:
            warnings.append(
                f"{path.name}: no machine-readable text on page(s) {', '.join(map(str, empty))} "
                "(likely scanned). A person needs to review them."
            )
        doc_type = classify(pages)
        if doc_type == "unknown":
            warnings.append(f"{path.name}: document type not recognised.")
        documents.append(Document(filename=path.name, doc_type=doc_type, pages=pages))
    return documents, warnings
