"""Stage 1d & 1e: Per-page document classifier & completeness audit (core/classifier.py).

Doc types:
  CONTRACTOR_LICENSE, OSHA_300A, EMR_LETTER, SURETY_LETTER,
  FINANCIAL_STATEMENT, ACORD_25, ENDORSEMENT, LITIGATION_DISCLOSURE,
  PROJECT_REFERENCES, OTHER

Handles merged multi-document PDFs, renamed files, and irrelevant pages.
"""
from __future__ import annotations

import re
from typing import Any

from schemas import DocType, PageSpan

# Weighted keyword/regex signatures per DocType
_SIGNATURES: dict[DocType, list[tuple[str, float]]] = {
    "CONTRACTOR_LICENSE": [
        (r"\bcontractor\s+licen[cs]e\b", 4.0),
        (r"\bstate\s+licen[cs]e\b", 3.5),
        (r"\blicense\s*(?:no\.?|number|#)\b", 3.0),
        (r"\b(?:c-10|c-2|master\s+electrician|electrical\s+contractor)\b", 2.5),
        (r"\bissuing\s+state\b", 2.0),
        (r"\bauthorized\s+scope\b", 1.5),
    ],
    "OSHA_300A": [
        (r"\bform\s*300a\b", 5.0),
        (r"\bosha\s*300a\b", 5.0),
        (r"\bsummary\s+of\s+work-related\s+injuries\b", 4.5),
        (r"\btotal\s+recordable\s+incident\s+rate\b", 3.5),
        (r"\btrir\b", 2.5),
        (r"\bdart\s+rate\b", 2.5),
        (r"\bhours\s+worked\b", 2.0),
    ],
    "EMR_LETTER": [
        (r"\bexperience\s+modification\s+rate\b", 4.5),
        (r"\bemr\s+letter\b", 4.5),
        (r"\bworkers\s+compensation\s+experience\b", 3.5),
        (r"\bncci\b", 2.5),
        (r"\bemr\s*[:\-]\s*\d+\.\d+\b", 2.0),
    ],
    "SURETY_LETTER": [
        (r"\bsurety\b", 4.0),
        (r"\bbonding\s+(?:capacity|letter|limit)\b", 4.5),
        (r"\bsingle[\s\-]*project\s+(?:bond\s+)?limit\b", 4.0),
        (r"\baggregate\s+(?:bond\s+)?limit\b", 3.5),
        (r"\bpenal\s+sum\b", 4.0),
        (r"\ba\.?m\.?\s*best\s*rating\b", 3.0),
    ],
    "FINANCIAL_STATEMENT": [
        (r"\bfinancial\s+statement\b", 4.0),
        (r"\bbalance\s+sheet\b", 4.0),
        (r"\bworking\s+capital\b", 3.5),
        (r"\baudit(?:ed)?\s+financial\b", 3.5),
        (r"\bcurrent\s+assets\b", 2.5),
        (r"\bcurrent\s+liabilities\b", 2.5),
    ],
    "ACORD_25": [
        (r"\bcertificate\s+of\s+liability\s+insurance\b", 5.0),
        (r"\bacord\s*25\b", 5.0),
        (r"\bcommercial\s+general\s+liability\b", 3.5),
        (r"\beach\s+occurrence\b", 2.5),
        (r"\bumbrella\s+(?:liability|excess)\b", 2.5),
        (r"\bworkers\s+compensation\b", 2.0),
    ],
    "ENDORSEMENT": [
        (r"\bcg\s*20\s*10\b", 4.5),
        (r"\bcg\s*20\s*37\b", 4.5),
        (r"\badditional\s+insured\s+endorsement\b", 4.5),
        (r"\bwaiver\s+of\s+subrogation\b", 4.0),
        (r"\bpolicy\s+endorsement\b", 3.5),
    ],
    "LITIGATION_DISCLOSURE": [
        (r"\blitigation\s+disclosure\b", 5.0),
        (r"\bactive\s+(?:lawsuits|suits|liens)\b", 4.0),
        (r"\bunresolved\s+judgment\b", 4.0),
        (r"\bdebarment\b", 3.0),
        (r"\blegal\s+affidavit\b", 3.5),
    ],
    "PROJECT_REFERENCES": [
        (r"\bproject\s+references\b", 4.5),
        (r"\bcomparable\s+projects\b", 4.0),
        (r"\bdata\s+center\s+(?:projects|experience|references)\b", 3.5),
        (r"\bpast\s+performance\b", 3.0),
    ],
}


def classify_page_multi(page: PageSpan, min_score: float = 2.0) -> tuple[DocType, list[DocType], float]:
    """Score a single page against weighted regex signatures and return (best_type, all_matched_types, best_score)."""
    text = page.text or ""
    scores: list[tuple[DocType, float]] = []
    for dtype, sigs in _SIGNATURES.items():
        total = 0.0
        for pat, weight in sigs:
            if re.search(pat, text, re.IGNORECASE):
                total += weight
        if total > 0:
            scores.append((dtype, total))

    if not scores:
        return "OTHER", ["OTHER"], 0.0

    scores.sort(key=lambda x: x[1], reverse=True)
    best_type, best_score = scores[0]
    matched = [dt for dt, sc in scores if sc >= min_score]
    if not matched:
        matched = [dt for dt, _ in scores]
    return best_type, matched, round(best_score, 2)


def classify_page(page: PageSpan) -> tuple[DocType, float]:
    """Score a single page against weighted regex signatures."""
    best_type, _, best_score = classify_page_multi(page)
    return best_type, best_score


def classify_packet(pages: list[PageSpan]) -> list[PageSpan]:
    """Classify every page in-place (single best + multi-label doc_types) and return the list."""
    for p in pages:
        dtype, dtypes, score = classify_page_multi(p)
        p.doc_type = dtype
        p.doc_types = dtypes
        p.classification_score = score
    return pages


def group_logical_documents(pages: list[PageSpan]) -> dict[DocType, list[PageSpan]]:
    """Group pages by classified DocTypes (a multi-section page appears under each matched DocType)."""
    grouped: dict[DocType, list[PageSpan]] = {}
    for p in pages:
        for dt in (p.doc_types or [p.doc_type]):
            grouped.setdefault(dt, []).append(p)
    return grouped


def audit_completeness(
    pages: list[PageSpan],
    required_documents: list[str],
) -> list[str]:
    """Stage 1e: Compare found logical documents against policy.required_documents."""
    present_types = {
        dt
        for p in pages
        for dt in (p.doc_types or [p.doc_type])
        if dt != "OTHER"
    }
    missing: list[str] = []
    for req in required_documents:
        # OSHA_300A requirement can also be satisfied by EMR_LETTER if both cover safety metrics
        if req == "OSHA_300A" and ("OSHA_300A" in present_types or "EMR_LETTER" in present_types):
            continue
        if req not in present_types:
            missing.append(req)
    return missing
