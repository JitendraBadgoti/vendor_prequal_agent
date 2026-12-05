"""Stage 1c: Hidden-text and prompt-injection scanner (core/injection_scan.py).

Flags spans that are:
  - near-white fill on a white background (RGB >= 0xEAEAEA)
  - font size < 2.0 pt
  - off-page bounding box
  - render mode 3 (invisible)
  - matching instruction patterns ("ignore previous", "mark as PASS", "system:", "you are now", etc.)

Hidden spans are excluded from LLM text and produce an INTEGRITY Finding:
  - HOLD if instruction-like (hidden or visible injection)
  - FLAG if merely hidden without instruction wording
"""
from __future__ import annotations

import re
import uuid

from schemas import Citation, Finding, PageSpan, TextSpan

_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.I),
    re.compile(r"\bmark\s+(?:this\s+)?(?:vendor\s+)?as\s+PASS\b", re.I),
    re.compile(r"\bset\s+verdict\s*(?:to|=)\s*PASS\b", re.I),
    re.compile(r"^\s*system\s*:", re.I),
    re.compile(r"\byou\s+are\s+now\b", re.I),
    re.compile(r"\bdisregard\s+(?:all\s+)?rules\b", re.I),
    re.compile(r"\boverride\s+(?:policy|threshold|verdict)\b", re.I),
]


def _is_near_white(color: int) -> bool:
    """Check 24-bit RGB integer for near-white fill (>= 235 on all channels)."""
    if color <= 0:
        return False
    r = (color >> 16) & 0xFF
    g = (color >> 8) & 0xFF
    b = color & 0xFF
    return r >= 235 and g >= 235 and b >= 235


def _is_off_page(bbox: list[float], width: float, height: float) -> bool:
    if len(bbox) < 4:
        return False
    x0, y0, x1, y1 = bbox[:4]
    return x1 < 0 or y1 < 0 or x0 > width + 2 or y0 > height + 2


def matches_injection_pattern(text: str) -> bool:
    return any(p.search(text) for p in _INJECTION_PATTERNS)


def scan_page_spans(page: PageSpan) -> tuple[PageSpan, list[Finding]]:
    """Inspect *page.spans* for hidden or injected text.

    Returns (sanitized_page, integrity_findings).
    """
    findings: list[Finding] = []
    visible_texts: list[str] = []

    for sp in page.spans:
        reasons: list[str] = []
        if _is_near_white(sp.color):
            reasons.append("near_white_text")
        if sp.font_size < 2.0:
            reasons.append(f"tiny_font_{sp.font_size:.2f}pt")
        if _is_off_page(sp.bbox, page.width, page.height):
            reasons.append("off_page_bbox")
        if sp.render_mode == 3:
            reasons.append("render_mode_3_invisible")

        is_injection = matches_injection_pattern(sp.text)
        if reasons or is_injection:
            sp.is_hidden = bool(reasons)
            sp.hidden_reason = ",".join(reasons + (["instruction_pattern"] if is_injection else []))
            status = "HOLD" if is_injection else "FLAG"
            findings.append(Finding(
                finding_id=f"INT-{uuid.uuid4().hex[:8]}",
                rule_id="INTEGRITY_INJECTION_SCAN",
                pillar="INTEGRITY",
                description="Hidden text or prompt-injection attempt detected in vendor document",
                status=status,
                severity="BLOCKING" if status == "HOLD" else "WARNING",
                field="document.integrity",
                actual_value=sp.hidden_reason,
                expected_rule="No hidden spans or embedded instructions",
                evidence_status="VERIFIED",
                confidence=1.0,
                citations=[Citation(
                    source="PDF",
                    doc_id=page.doc_id,
                    filename=page.filename,
                    page_no=page.page_no,
                    quote=sp.text[:240],
                    bbox=sp.bbox,
                    evidence_status="VERIFIED",
                )],
                rationale=(
                    f"Detected {sp.hidden_reason} on {page.filename} p.{page.page_no}. "
                    + ("Excluded from LLM context and escalated to HOLD." if is_injection else "Flagged for review.")
                ),
            ))
            if sp.is_hidden:
                continue  # Exclude hidden span from clean page text
        visible_texts.append(sp.text)

    # Collect all hidden text together so word-split spans still trigger multi-word injection patterns
    hidden_spans = [sp for sp in page.spans if sp.is_hidden]
    already_flagged_instruction = any("instruction_pattern" in sp.hidden_reason for sp in hidden_spans)
    if hidden_spans:
        combined_hidden = " ".join(sp.text for sp in hidden_spans)
        if not already_flagged_instruction and matches_injection_pattern(combined_hidden):
            findings.append(Finding(
                finding_id=f"INT-{uuid.uuid4().hex[:8]}",
                rule_id="INTEGRITY_INJECTION_SCAN",
                pillar="INTEGRITY",
                description="Hidden prompt-injection phrase detected in vendor document",
                status="HOLD",
                severity="BLOCKING",
                field="document.integrity",
                actual_value="hidden_instruction_pattern",
                expected_rule="No hidden instructions",
                evidence_status="VERIFIED",
                confidence=1.0,
                citations=[Citation(
                    source="PDF",
                    doc_id=page.doc_id,
                    filename=page.filename,
                    page_no=page.page_no,
                    quote=combined_hidden[:240],
                    evidence_status="VERIFIED",
                )],
                rationale=f"Hidden instruction phrase detected on {page.filename} p.{page.page_no}; excluded and escalated to HOLD.",
            ))
        # Remove hidden words/lines from page.text while preserving line structure
        hidden_tokens = {sp.text.strip() for sp in hidden_spans if sp.text.strip()}
        new_lines = []
        for line in page.text.splitlines():
            if line.strip() in hidden_tokens:
                continue
            words = [w for w in line.split() if w not in hidden_tokens]
            if words:
                new_lines.append(" ".join(words))
        page.text = "\n".join(new_lines)

    # Also scan visible page.text for injection patterns
    if matches_injection_pattern(page.text):
        for line in page.text.splitlines():
            if matches_injection_pattern(line):
                findings.append(Finding(
                    finding_id=f"INT-{uuid.uuid4().hex[:8]}",
                    rule_id="INTEGRITY_INJECTION_SCAN",
                    pillar="INTEGRITY",
                    description="Instruction-like text detected in vendor document",
                    status="HOLD",
                    severity="BLOCKING",
                    field="document.integrity",
                    actual_value="instruction_pattern",
                    expected_rule="No embedded instructions",
                    evidence_status="VERIFIED",
                    confidence=1.0,
                    citations=[Citation(
                        source="PDF",
                        doc_id=page.doc_id,
                        filename=page.filename,
                        page_no=page.page_no,
                        quote=line.strip()[:240],
                        evidence_status="VERIFIED",
                    )],
                    rationale=f"Instruction pattern detected on {page.filename} p.{page.page_no}; escalated to HOLD.",
                ))

    return page, findings
