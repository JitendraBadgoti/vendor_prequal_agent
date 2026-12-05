"""Pytest fixtures: stub _call_gemini in sandboxed unit tests so tests run deterministically."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

import core.llm_router as llm_router
from schemas import ExtractedField, PageSpan

_TEST_PATTERNS: list[tuple[str, str]] = [
    ("license.number", r"License\s*(?:No\.?|Number|#)\s*[:\-]\s*([A-Z0-9\-]+)"),
    ("license.state", r"(?:Issuing\s*State|State)\s*[:\-]\s*([A-Za-z ]+)"),
    ("license.holder_legal_name", r"(?:Licensee|Holder\s*Legal\s*Name|Entity\s*Name)\s*[:\-]\s*(.+)"),
    ("license.status", r"(?:License\s*Status|Status)\s*[:\-]\s*([A-Za-z ]+)"),
    ("license.expiry_date", r"(?:Expiration\s*Date|Expiry\s*Date)\s*[:\-]\s*(.+)"),
    ("safety.establishment_name", r"(?:Establishment\s*Name|Company)\s*[:\-]\s*(.+)"),
    ("safety.emr_latest", r"(?:Experience\s*Modification\s*Rate(?:\s*\(EMR\))?|EMR)\s*[:\-]\s*(\d+(?:\.\d+)?)"),
    ("safety.trir_latest", r"(?:Total\s*Recordable\s*Incident\s*Rate(?:\s*\(TRIR\))?|TRIR)\s*[:\-]\s*(\d+(?:\.\d+)?)"),
    ("safety.total_cases", r"(?:Total\s*Recordable\s*Cases|Total\s*Cases)\s*[:\-]\s*(\d+)"),
    ("safety.hours_worked", r"(?:Total\s*Hours\s*Worked|Hours\s*Worked)\s*[:\-]\s*([\d,]+)"),
    ("bond.single_project_limit_usd", r"(?:Single[\s\-]*Project\s*(?:Bond\s*)?Limit)\s*[:\-]\s*(\$[\d,.]+(?:\s*(?:Million|M|K))?)"),
    ("bond.aggregate_limit_usd", r"(?:Aggregate\s*(?:Bond\s*)?Limit)\s*[:\-]\s*(\$[\d,.]+(?:\s*(?:Million|M|K))?)"),
    ("bond.bonded_principal", r"(?:Bonded\s*Principal|Principal)\s*[:\-]\s*(.+)"),
    ("insurance.named_insured", r"(?:Named\s*Insured|Insured)\s*[:\-]\s*(.+)"),
    ("insurance.cgl_per_occurrence_usd", r"(?:General\s*Liability(?:\s*Each\s*Occurrence)?|Each\s*Occurrence)\s*[:\-]\s*(\$[\d,.]+(?:\s*(?:Million|M|K))?)"),
    ("insurance.umbrella_usd", r"(?:Umbrella(?:\s*Liability)?(?:\s*Limit)?)\s*[:\-]\s*(\$[\d,.]+(?:\s*(?:Million|M|K))?)"),
    ("insurance.expiry_date", r"(?:Policy\s*Expir(?:ation|y)\s*Date|Expiration\s*Date)\s*[:\-]\s*(.+)"),
    ("litigation.unresolved_judgment_usd", r"(?:Unresolved\s*Judgments?)\s*[:\-]\s*(\$[\d,.]+(?:\s*(?:Million|M|K))?)"),
    ("experience.comparable_projects_count", r"(?:Comparable\s*(?:Data\s*Center\s*)?Projects(?:\s*Count)?)\s*[:\-]\s*(\d+)"),
]


@pytest.fixture(autouse=True)
def _stub_gemini_in_tests(monkeypatch, tmp_path):
    import core.local_runtime as local_runtime
    monkeypatch.setattr(local_runtime, "DEFAULT_RUNTIME_CONFIG_PATH", tmp_path / "runtime_config.json")
    monkeypatch.setenv("GEMINI_API_KEY", "test-stub-key")

    def fake_call_gemini(api_key: str, model: str, page: PageSpan, wanted_fields: list[str]):
        wanted = set(wanted_fields)
        out: list[ExtractedField] = []
        seen: set[str] = set()
        for line in page.text.splitlines():
            clean = line.strip()
            if not clean:
                continue
            for fname, pat in _TEST_PATTERNS:
                if fname not in wanted or fname in seen:
                    continue
                m = re.search(pat, clean, re.IGNORECASE)
                if m:
                    val: Any = m.group(1).strip()
                    if fname == "safety.hours_worked":
                        val = val.replace(",", "")
                    out.append(ExtractedField(
                        field=fname, value=val, quote=clean,
                        doc_id=page.doc_id, page_no=page.page_no, llm_confidence=0.95,
                    ))
                    seen.add(fname)
            if "insurance.additional_insured_present" in wanted and "insurance.additional_insured_present" not in seen:
                if re.search(r"additional\s+insured", clean, re.IGNORECASE):
                    neg = bool(re.search(r"\b(not\s+included|omitted|none|excluded)\b", clean, re.IGNORECASE))
                    out.append(ExtractedField(
                        field="insurance.additional_insured_present", value=not neg, quote=clean,
                        doc_id=page.doc_id, page_no=page.page_no, llm_confidence=0.95,
                    ))
                    seen.add("insurance.additional_insured_present")
        return out, 100, 50

    monkeypatch.setattr(llm_router, "_call_gemini", fake_call_gemini)
