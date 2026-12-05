"""Unit tests for Stage 3 grounding gate (core/verifier.py)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.verifier import parse_currency, parse_date_with_locale, verify_extracted_fields
from schemas import ExtractedField, PageSpan


def _page(doc_id: str, page_no: int, text: str, is_ocr: bool = False) -> PageSpan:
    return PageSpan(
        doc_id=doc_id,
        filename=f"{doc_id}.pdf",
        page_no=page_no,
        text=text,
        is_ocr=is_ocr,
        ocr_conf=0.88 if is_ocr else 1.0,
    )


def test_exact_match_verified():
    pages = [_page("d1", 1, "Single-Project Bond Limit: $2,500,000\nEMR: 0.85")]
    ef = ExtractedField(
        field="bond.single_project_limit_usd",
        value=2_500_000,
        quote="Single-Project Bond Limit: $2,500,000",
        doc_id="d1",
        page_no=1,
        llm_confidence=0.95,
    )
    facts, failures = verify_extracted_fields([ef], pages)
    assert not failures
    assert facts[0].evidence_status == "VERIFIED"
    assert facts[0].value == 2_500_000.0


def test_digit_exact_blocks_fuzzy_digit_swap():
    # "EMR is 0.96" vs "EMR is 0.98" has high non-digit similarity, MUST fail digit-exact check
    pages = [_page("d1", 1, "Experience Modification Rate: EMR is 0.96 for 2026.")]
    ef = ExtractedField(
        field="safety.emr_latest",
        value=0.98,
        quote="EMR is 0.98 for 2026.",
        doc_id="d1",
        page_no=1,
        llm_confidence=0.9,
    )
    facts, failures = verify_extracted_fields([ef], pages)
    assert len(failures) == 1
    assert facts[0].evidence_status == "UNVERIFIED"
    assert facts[0].value is None


def test_corrected_page_updates_citation():
    pages = [
        _page("d1", 1, "Cover Page: GridSpec Industrial LLC"),
        _page("d1", 2, "License Status: ACTIVE, Expiration Date: 2029-03-31"),
    ]
    ef = ExtractedField(
        field="license.expiry_date",
        value="2029-03-31",
        quote="Expiration Date: 2029-03-31",
        doc_id="d1",
        page_no=1,  # wrong page claimed
        llm_confidence=0.92,
    )
    facts, failures = verify_extracted_fields([ef], pages)
    assert not failures
    assert facts[0].evidence_status == "CORRECTED_PAGE"
    assert facts[0].citations[0].page_no == 2


def test_currency_scale_shorthand():
    assert parse_currency("$2.5M") == 2_500_000.0
    assert parse_currency("$15,000,000") == 15_000_000.0
    assert parse_currency("$450K") == 450_000.0


def test_ambiguous_date_respects_locale_and_auto_fails():
    d_us, err_us = parse_date_with_locale("03/04/2026", locale="US")
    assert err_us == "" and d_us.month == 3 and d_us.day == 4

    d_intl, err_intl = parse_date_with_locale("03/04/2026", locale="INTL")
    assert err_intl == "" and d_intl.month == 4 and d_intl.day == 3

    d_auto, err_auto = parse_date_with_locale("03/04/2026", locale="AUTO")
    assert d_auto is None and "ambiguous" in err_auto


def test_ocr_confusable_character_rejected():
    pages = [_page("d1", 1, "Single-Project Limit: $2,5O0,000", is_ocr=True)]
    ef = ExtractedField(
        field="bond.single_project_limit_usd",
        value=2_500_000,
        quote="Single-Project Limit: $2,5O0,000",
        doc_id="d1",
        page_no=1,
        llm_confidence=0.80,
    )
    facts, failures = verify_extracted_fields([ef], pages)
    assert len(failures) == 1
    assert facts[0].evidence_status == "UNVERIFIED"


def test_multi_date_quote_range_verifies_expiry_date():
    pages = [_page("d1", 1, "Policy Period: 2026-09-01 to 2027-09-01")]
    ef = ExtractedField(
        field="insurance.expiry_date",
        value="2027-09-01",
        quote="Policy Period: 2026-09-01 to 2027-09-01",
        doc_id="d1",
        page_no=1,
        llm_confidence=0.95,
    )
    facts, failures = verify_extracted_fields([ef], pages, locale="US")
    assert failures == []
    assert facts[0].evidence_status == "VERIFIED"
    assert facts[0].value == "2027-09-01"


def test_zero_word_numeric_grounding():
    pages = [_page("d1", 1, "Litigation History: None — zero active lawsuits or claims")]
    ef = ExtractedField(
        field="litigation.active_suits_count",
        value=0.0,
        quote="Litigation History: None — zero active lawsuits or claims",
        doc_id="d1",
        page_no=1,
        llm_confidence=0.92,
    )
    facts, failures = verify_extracted_fields([ef], pages, locale="US")
    assert failures == []
    assert facts[0].evidence_status == "VERIFIED"
    assert facts[0].value == 0.0


def test_same_line_date_fallback_verifies():
    pages = [_page("d1", 1, "Status: ACTIVE | Expiry: 2028-06-30")]
    ef = ExtractedField(
        field="license.expiry_date",
        value="2028-06-30",
        quote="Status: ACTIVE",
        doc_id="d1",
        page_no=1,
        llm_confidence=0.90,
    )
    facts, failures = verify_extracted_fields([ef], pages, locale="US")
    assert failures == []
    assert facts[0].evidence_status == "VERIFIED"
    assert facts[0].value == "2028-06-30"


def test_date_range_table_row_zero_word_and_acord_abbreviations():
    pages = [
        _page(
            "d1",
            1,
            "Effective 2026-09-01 to Expiration 2027-09-01\n"
            "| Issue Date | 2024-06-15 |\n"
            "OSHA Willful Citations: None\n"
            "Blanket Add'l Insured per ISO CG 20 10",
        )
    ]
    extracted = [
        ExtractedField(
            field="insurance.expiry_date",
            value="2027-09-01",
            quote="Effective 2026-09-01 to Expiration 2027-09-01",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="license.issue_date",
            value="2024-06-15",
            quote="| Issue Date | 2024-06-15 |",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="safety.citations_disclosed",
            value="0",
            quote="OSHA Willful Citations: None",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.92,
        ),
        ExtractedField(
            field="insurance.additional_insured_owner",
            value=True,
            quote="Blanket Add'l Insured per ISO CG 20 10",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.94,
        ),
    ]
    facts, failures = verify_extracted_fields(extracted, pages, locale="US")
    assert failures == []
    assert [f.evidence_status for f in facts] == ["VERIFIED", "VERIFIED", "VERIFIED", "VERIFIED"]
    assert facts[0].value == "2027-09-01"
    assert facts[1].value == "2024-06-15"
    assert facts[2].value == "0"
    assert facts[3].value is True


def test_row_count_and_expanded_row_date_windows():
    table_quote = (
        "| Project Name | Client | Contract Value |\n"
        "|---|---|---|\n"
        "| Data Center West 480V | Hyperscale Co | $5.2M |\n"
        "| Substation Alpha | GridCorp | $4.8M |\n"
        "| Switchgear Upgrade | CloudOps | $3.9M |"
    )
    pages = [
        _page(
            "d1",
            1,
            table_quote + "\nEffective: 2026-09-01 to 2027-09-01\n| Issue Date | 2024-06-15 |",
        )
    ]
    extracted = [
        ExtractedField(
            field="experience.comparable_projects_count",
            value=3.0,
            quote=table_quote,
            doc_id="d1",
            page_no=1,
            llm_confidence=0.92,
        ),
        ExtractedField(
            field="insurance.expiry_date",
            value="2027-09-01",
            quote="Effective: 2026-09-01",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.93,
        ),
        ExtractedField(
            field="license.issue_date",
            value="2024-06-15",
            quote="| Issue Date |",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.91,
        ),
    ]
    facts, failures = verify_extracted_fields(extracted, pages, locale="US")
    assert failures == []
    assert [f.evidence_status for f in facts] == ["VERIFIED", "VERIFIED", "VERIFIED"]
    assert facts[0].value == 3.0
    assert facts[1].value == "2027-09-01"
    assert facts[2].value == "2024-06-15"


def test_currency_formats_and_page_grounded_date_fallback():
    pages = [
        _page(
            "d1",
            1,
            "$2,000,000 Each Occurrence\n"
            "Contractor Details\n"
            "Issue Date: June 15, 2024\n"
            "Other text",
        )
    ]
    extracted = [
        ExtractedField(
            field="insurance.cgl_per_occurrence_usd",
            value=2000000,
            quote="$2,000,000 Each Occurrence",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="insurance.cgl_per_occurrence_usd",
            value="$2,000,000",
            quote="$2,000,000 Each Occurrence",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="insurance.cgl_per_occurrence_usd",
            value="2,000,000",
            quote="$2,000,000 Each Occurrence",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="insurance.cgl_per_occurrence_usd",
            value="USD 2,000,000",
            quote="$2,000,000 Each Occurrence",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="license.issue_date",
            value="2024-06-15",
            quote="Issue Date",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.90,
        ),
        ExtractedField(
            field="license.expiry_date",
            value="2099-12-31",
            quote="Contractor Details",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.90,
        ),
    ]
    facts, failures = verify_extracted_fields(extracted, pages, locale="US")
    assert [f.evidence_status for f in facts[:5]] == ["VERIFIED"] * 5
    assert facts[0].value == 2_000_000.0
    assert facts[1].value == 2_000_000.0
    assert facts[2].value == 2_000_000.0
    assert facts[3].value == 2_000_000.0
    assert facts[4].value == "2024-06-15"
    assert facts[5].evidence_status == "UNVERIFIED"
    assert len(failures) == 1
    assert "date_mismatch" in failures[0].reason or failures[0].reason in ("no_date_found", "date_not_in_quote")


def test_line_wrapped_iso_dates_and_next_line_expiry():
    pages = [
        _page(
            "d1",
            1,
            "| California CSLB | CA-EC-8842910 | C-10 Electrical Contractor | ACTIVE | 2024- 07-01 | 2028-06- 30 |\n"
            "Travelers Surety Letter dated 2026-11- 18\n"
            "Effective Date: 2026-09-01\n"
            "Expiration Date: 2027-09- 01\n"
            "| Issue Date | June 15, 2024 |",
        )
    ]
    extracted = [
        ExtractedField(
            field="license.issue_date",
            value="2024-07-01",
            quote="| California CSLB | CA-EC-8842910 | C-10 Electrical Contractor | ACTIVE | 2024- 07-01 | 2028-06- 30 |",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="license.expiry_date",
            value="2028-06-30",
            quote="| California CSLB | CA-EC-8842910 | C-10 Electrical Contractor | ACTIVE | 2024- 07-01 | 2028-06- 30 |",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="bond.letter_date",
            value="2026-11-18",
            quote="Travelers Surety Letter dated 2026-11- 18",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="insurance.expiry_date",
            value="2027-09-01",
            quote="Effective Date: 2026-09-01",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.95,
        ),
        ExtractedField(
            field="license.issue_date",
            value="2024-06-15",
            quote="Issue Date",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.90,
        ),
        ExtractedField(
            field="license.expiry_date",
            value="2099-01-01",
            quote="Effective Date: 2026-09-01",
            doc_id="d1",
            page_no=1,
            llm_confidence=0.90,
        ),
    ]
    facts, failures = verify_extracted_fields(extracted, pages, locale="US")
    assert [f.evidence_status for f in facts[:5]] == ["VERIFIED"] * 5
    assert facts[0].value == "2024-07-01"
    assert facts[1].value == "2028-06-30"
    assert facts[2].value == "2026-11-18"
    assert facts[3].value == "2027-09-01"
    assert facts[4].value == "2024-06-15"
    assert facts[5].evidence_status == "UNVERIFIED"
    assert len(failures) == 1
