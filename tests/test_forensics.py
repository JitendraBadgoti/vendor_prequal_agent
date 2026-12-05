"""Unit tests for Stage 4b cross-document forensics (core/forensics.py)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.forensics import run_forensics
from schemas import Citation, Fact, ProjectContext, RegistryResult


def _fact(key: str, val) -> Fact:
    return Fact(
        key=key,
        value=val,
        evidence_status="VERIFIED",
        source="PDF",
        citations=[Citation(source="PDF", doc_id="d1", filename="doc.pdf", page_no=1, quote=str(val))],
    )


def test_entity_mismatch_triggers_hold():
    facts = [
        _fact("license.holder_legal_name", "PowerFlow Electric Inc"),
        _fact("insurance.named_insured", "Completely Different Holdings LLC"),
    ]
    derived, findings = run_forensics(facts, ProjectContext())
    assert any(f.rule_id == "FORENSICS_ENTITY_ALIGNMENT" and f.status == "HOLD" for f in findings)


def test_trir_math_mismatch_detected():
    # 10 cases * 200,000 / 200,000 hours = 10.0, but vendor reports 0.45
    facts = [
        _fact("safety.total_cases", 10),
        _fact("safety.hours_worked", 200_000),
        _fact("safety.trir_latest", 0.45),
    ]
    _, findings = run_forensics(facts, ProjectContext())
    assert any(f.rule_id == "FORENSICS_TRIR_MATH" and f.status == "HOLD" for f in findings)


def test_registry_vs_pdf_discrepancy_triggers_critical_finding():
    facts = [_fact("license.status", "ACTIVE")]
    reg = RegistryResult(
        status="FOUND",
        record={"status": "EXPIRED", "expiry_date": "2026-11-07"},
        source_name="SYNTHETIC_SQLITE",
        record_id="LIC-1-CA-EC-1048273",
    )
    _, findings = run_forensics(facts, ProjectContext(), license_reg=reg)
    assert any(f.rule_id == "CRITICAL_DISCREPANCY_LICENSE_STATUS" and f.status == "FAIL" for f in findings)


def test_mixed_single_page_multi_label_routing(monkeypatch):
    from core.classifier import audit_completeness, classify_packet
    from core.llm_router import extract_packet
    from schemas import PageSpan, RuntimeConfig

    combined_text = (
        "State Contractor License Number TX-EC-5591042 Issuing State TX\n"
        "OSHA 300A Summary of Work-Related Injuries TRIR 0.85 Experience Modification Rate EMR: 0.92\n"
        "Surety Bonding Capacity Single-Project Limit $6,000,000 A.M. Best Rating A+\n"
        "ACORD 25 Certificate of Liability Insurance Commercial General Liability $2,000,000\n"
        "Litigation Disclosure: No active lawsuits or unresolved judgment."
    )
    page = PageSpan(doc_id="d_mix", filename="combined.pdf", page_no=1, text=combined_text, sha256="mix1")
    classify_packet([page])

    for expected in ("CONTRACTOR_LICENSE", "OSHA_300A", "SURETY_LETTER", "ACORD_25", "LITIGATION_DISCLOSURE"):
        assert expected in page.doc_types

    missing = audit_completeness(
        [page], ["CONTRACTOR_LICENSE", "OSHA_300A", "SURETY_LETTER", "ACORD_25", "LITIGATION_DISCLOSURE"]
    )
    assert missing == []

    captured_wanted = []

    def _fake_gemini(api_key, model, pg, wanted):
        captured_wanted.extend(wanted)
        return [], 10, 5

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("core.llm_router._call_gemini", _fake_gemini)
    extract_packet([page], bypass_cache=True, runtime_config=RuntimeConfig(mode="cloud"))

    for key in ("license.number", "safety.emr_latest", "bond.single_project_limit_usd", "insurance.cgl_per_occurrence_usd", "litigation.active_suits_count"):
        assert key in captured_wanted
