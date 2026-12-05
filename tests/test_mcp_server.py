"""Integration tests for FastMCP server tools (tests/test_mcp_server.py)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server

SAMPLE_DIR = ROOT / "sample_data"


def test_list_policies():
    policies = server.list_policies()
    assert len(policies) >= 1
    assert any(p["policy_id"] == "us_datacenter_480v_v1" for p in policies)


def test_prequalify_vendor_a_b_c_d_traps():
    # Vendor A -> FAIL
    a_pdfs = sorted(str(p) for p in (SAMPLE_DIR / "vendor_a").glob("*.pdf"))
    rep_a = server.prequalify_vendor("v-a", "PowerFlow Electric Inc", a_pdfs)
    assert rep_a["verdict"] == "FAIL"
    assert rep_a["eligible_for_award"] is False

    # Vendor B -> FLAG (EMR 0.96 passes; missing Additional Insured triggers FLAG)
    b_pdfs = sorted(str(p) for p in (SAMPLE_DIR / "vendor_b").glob("*.pdf"))
    rep_b = server.prequalify_vendor("v-b", "GridSpec Industrial LLC", b_pdfs)
    assert rep_b["verdict"] == "FLAG"
    assert rep_b["eligible_for_award"] is True

    # Vendor C -> HOLD_FOR_HUMAN, then resubmit_documents -> PASS
    c_pdfs = sorted(str(p) for p in (SAMPLE_DIR / "vendor_c").glob("*.pdf"))
    rep_c = server.prequalify_vendor("v-c", "VoltMaster Systems Corp", c_pdfs)
    assert rep_c["verdict"] == "HOLD_FOR_HUMAN"
    assert rep_c["eligible_for_award"] is False

    c_extra = sorted(str(p) for p in (SAMPLE_DIR / "vendor_c_resubmit").glob("*.pdf"))
    resub = server.resubmit_documents(rep_c["run_id"], c_extra)
    assert resub["report"]["version"] == 2
    assert resub["report"]["verdict"] in ("PASS", "FLAG")
    assert resub["report"]["eligible_for_award"] is True

    # Vendor D -> Adversarial (hidden injection + TRIR math + registry discrepancy) -> FAIL / BLOCKED
    d_pdfs = sorted(str(p) for p in (SAMPLE_DIR / "vendor_d").glob("*.pdf"))
    rep_d = server.prequalify_vendor("v-d", "Phantom Shield Electric LLC", d_pdfs)
    assert rep_d["verdict"] == "FAIL"
    assert len(rep_d["integrity_findings"]) >= 2


def test_evaluate_vendor_pool():
    pool = server.evaluate_vendor_pool([
        {
            "vendor_id": "v-a",
            "vendor_legal_name": "PowerFlow Electric Inc",
            "packet": sorted(str(p) for p in (SAMPLE_DIR / "vendor_a").glob("*.pdf")),
        },
        {
            "vendor_id": "v-b",
            "vendor_legal_name": "GridSpec Industrial LLC",
            "packet": sorted(str(p) for p in (SAMPLE_DIR / "vendor_b").glob("*.pdf")),
        },
    ])
    assert pool["eligible_vendors"] == ["v-b"]
    assert len(pool["disqualified_or_held"]) == 1
