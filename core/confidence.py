"""Stage 6: Computed confidence model (core/confidence.py).

Per-finding confidence is computed deterministically, never taken verbatim from LLM:
  c = 0.45*grounding + 0.20*corroboration + 0.15*source_quality
    + 0.10*cross_doc_agreement + 0.10*llm_conf

  grounding:           1.0 verified exact, 0.8 corrected page, 0.0 unverified/missing
  corroboration:       1.0 registry FOUND & agrees, 0.5 no registry applicable, 0.0 conflict
  source_quality:      1.0 native text, scaled by OCR word confidence on scanned pages
  cross_doc_agreement: 1.0 agrees across docs, 0.5 n/a, 0.0 conflict
  if evidence_status != VERIFIED: c = min(c, 0.30)  (with CORRECTED_PAGE capped slightly higher at 0.80 via formula)
"""
from __future__ import annotations

from schemas import Fact, Finding


def compute_fact_confidence(fact: Fact | None) -> float:
    if fact is None:
        return 0.0

    if fact.evidence_status == "VERIFIED":
        grounding = 1.0
    elif fact.evidence_status == "CORRECTED_PAGE":
        grounding = 0.8
    else:
        grounding = 0.0

    corroboration = fact.corroboration_score
    source_quality = fact.ocr_conf if fact.is_ocr else 1.0
    cross_doc = fact.cross_doc_agreement
    llm_conf = fact.llm_confidence if fact.source == "PDF" else 1.0

    c = (
        0.45 * grounding
        + 0.20 * corroboration
        + 0.15 * source_quality
        + 0.10 * cross_doc
        + 0.10 * llm_conf
    )

    if fact.evidence_status not in ("VERIFIED", "CORRECTED_PAGE"):
        c = min(c, 0.30)

    return round(max(0.0, min(1.0, c)), 4)


def compute_report_confidence(findings: list[Finding]) -> float:
    """Report-level confidence:
    - Verified FAIL findings: min over verified FAILs (high confidence in proven disqualification).
    - HOLD / unverified blocking findings (e.g. missing docs): mean across all findings so
      verified pillars contribute partial confidence instead of collapsing to 0.0.
    - PASS / FLAG: mean over verified findings.
    """
    verified_fails = [
        f for f in findings
        if f.status == "FAIL" and f.evidence_status in ("VERIFIED", "CORRECTED_PAGE")
    ]
    if verified_fails:
        return round(min(f.confidence for f in verified_fails), 4)

    blocking = [f for f in findings if f.status in ("FAIL", "HOLD")]
    if blocking:
        all_confs = [f.confidence for f in findings]
        return round(sum(all_confs) / len(all_confs), 4) if all_confs else 0.0

    verified = [f.confidence for f in findings if f.evidence_status in ("VERIFIED", "CORRECTED_PAGE")]
    target = verified if verified else [f.confidence for f in findings]
    if not target:
        return 0.0
    return round(sum(target) / len(target), 4)
