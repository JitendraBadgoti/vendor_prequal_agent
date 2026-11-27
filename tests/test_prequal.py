import asyncio
import io
import json
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "web"), str(ROOT / "generator")]

import make_packets  # noqa: E402
from prequal import extract_llm, extract_offline  # noqa: E402
from prequal.engine import evaluate  # noqa: E402
from prequal.models import Document, Fact, Page, ProjectRequirements  # noqa: E402
from prequal.parsing import normalise_entity, normalise_year, parse_date, parse_money  # noqa: E402
from prequal.verify import verify  # noqa: E402


@pytest.fixture(scope="session")
def data(tmp_path_factory):
    base = tmp_path_factory.mktemp("data")
    make_packets.OUT = base / "vendors"
    for vendor in make_packets.vendors():
        make_packets.write_packet(vendor)
    (base / "project_requirements.json").write_text(json.dumps(make_packets.REQUIREMENTS))
    return base


@pytest.fixture
def req():
    return ProjectRequirements.model_validate(make_packets.REQUIREMENTS)


def run(data, vendor, req, mode="offline"):
    return evaluate(data / "vendors" / vendor, req, mode)


def problems(card):
    return {r.criterion_id: r.verdict for r in card.pillar_breakdown if r.verdict != "PASS"}


# ---------- the six profiles ----------
@pytest.mark.parametrize("vendor,status,expected", [
    ("northgrid-electromech", "PASS", {}),
    ("sahyadri-power", "FLAG", {"insurance_validity": "FLAG", "debt_equity": "FLAG"}),
    ("kestrel-mep", "FLAG", dict.fromkeys(
        ["turnover", "revenue_trend", "net_worth", "current_ratio", "debt_equity", "audit_status"], "MISSING_EVIDENCE")),
    ("voltline-engineering", "FAIL", {"license_validity": "FAIL", "license_status": "FAIL"}),
    ("harbourline-infra", "FAIL", {"debarment": "FAIL", "emr": "FLAG"}),
    ("apex-mep-works", "FAIL", {"entity_match": "FAIL", "emr": "FLAG", "trir": "FLAG", "insurance_validity": "FLAG",
                                "arbitration": "FLAG", "verification": "FLAG"}),
])
def test_profiles(data, req, vendor, status, expected):
    card = run(data, vendor, req)
    assert card.overall_status == status
    assert problems(card) == expected
    assert card.human_action_required == (status != "PASS")
    assert card.rejected_facts == 0
    assert (card.composite_score <= 49) == (status == "FAIL")
    assert card.estimated_cost_usd == 0 and card.latency_seconds >= 0


def test_every_citation_is_verbatim(data, req):
    from prequal.ingest import load_packet
    from prequal.parsing import squash
    for folder in (data / "vendors").iterdir():
        docs, _ = load_packet(folder)
        pages = {(d.filename, p.number): squash(p.text) for d in docs for p in d.pages}
        for row in evaluate(folder, req, "offline").pillar_breakdown:
            for c in row.citations:
                assert squash(c.verbatim_quote) in pages[(c.source_file, c.page_number)]


# ---------- thresholds and dates ----------
def test_expiry_before_mobilization_flags(data, req):
    later = req.model_copy(update={"mobilization_date": date(2028, 10, 15), "completion_date": date(2029, 1, 1)})
    row = next(r for r in run(data, "northgrid-electromech", later).pillar_breakdown
               if r.criterion_id == "insurance_validity")
    assert row.verdict == "FLAG" and "before mobilization" in row.rationale


def test_expiry_warning_window(data, req):
    soon = req.model_copy(update={"evaluation_date": date(2029, 3, 1), "mobilization_date": date(2026, 1, 1),
                                  "completion_date": date(2029, 3, 15)})
    assert problems(run(data, "northgrid-electromech", soon))["license_validity"] == "FLAG"


def test_turnover_threshold_fails(data, req):
    big = req.model_copy(update={"contract_value": 2_000_000_000})
    card = run(data, "northgrid-electromech", big)
    assert card.overall_status == "FAIL" and problems(card)["turnover"] == "FAIL"


# ---------- parsers ----------
@pytest.mark.parametrize("text,value", [
    ("INR 182.40 Crore", 1_824_000_000), ("Rs. 45 Lakh", 4_500_000), ("₹1,82,40,000", 18_240_000),
    ("(INR 2.5 Cr)", -25_000_000), ("INR -3 Crore", -30_000_000), ("USD 5 million", None),
    ("182.40", None), ("INR 5 Crore and INR 2 Crore", None),
])
def test_money(text, value):
    assert parse_money(text) == (pytest.approx(value) if value is not None else None)


@pytest.mark.parametrize("text", ["31 March 2027", "31-03-2027", "31/03/2027", "2027-03-31", "March 31, 2027"])
def test_dates(text):
    assert parse_date(text) == date(2027, 3, 31)


def test_ambiguous_date_and_names():
    assert parse_date("01 April 2026 to 31 March 2027") is None
    assert normalise_year("FY 2025-2026") == normalise_year("FY25-26") == "FY2025-26"
    assert normalise_entity("M/s. Apex MEP Works (P) Ltd.") == normalise_entity("Apex MEP Works Private Limited")


@pytest.mark.parametrize("field,sentence,expected", [
    ("safety.stop_work", "A stop-work order was issued on 3 May 2026 and has not been lifted.", "active"),
    ("safety.stop_work", "No stop-work order has been issued against the firm.", "none"),
    ("legal.debarment", "The firm has been debarred and has not filed an appeal.", "active"),
    ("legal.debarment", "The firm is currently blacklisted by the client.", "active"),
    ("legal.debarment", "The firm has never been debarred or blacklisted.", "none"),
    ("legal.fraud_judgment", "A director was convicted of fraud and has not appealed.", "active"),
    ("legal.tax_default", "The firm has not paid its tax dues for 2025.", "active"),
])
def test_clause_reading(field, sentence, expected):
    assert extract_offline.classify_clause(field, sentence) == expected


# ---------- citation verifier ----------
DOC = Document(filename="a.pdf", doc_type="safety", pages=[Page(number=1, text="EMR: 1.15\nAudit done.")])


@pytest.mark.parametrize("value,quote,page,ok", [
    ("1.15", "EMR: 1.15", 1, True),
    ("0.85", "EMR: 0.85", 1, False),   # invented quote
    ("0.85", "EMR: 1.15", 1, False),   # real quote, invented value
    ("1.1", "EMR: 1.15", 1, False),    # truncated number
    ("1.15", "EMR: 1.15", 2, False),   # wrong page
])
def test_verifier(value, quote, page, ok):
    fact = Fact(field="safety.emr", value_text=value, quote=quote, source_file="a.pdf", page_number=page)
    assert verify([fact], [DOC])[0].verified is ok


# ---------- Claude path, with the network call replaced ----------
def test_hallucinated_llm_value_is_rejected(data, req, monkeypatch):
    def fake_call(model, key, doc):
        facts = []
        for f in extract_offline.extract([doc]):
            item = f.model_dump(include={"field", "value_text", "quote", "page_number", "period",
                                         "classification", "confidence"})
            if f.field == "safety.emr":
                item.update(value_text="0.50", quote="Experience Modification Rate (EMR): 0.50")
            facts.append(item)
        return {"stop_reason": "end_turn", "usage": {"input_tokens": 1000, "output_tokens": 200},
                "content": [{"type": "text", "text": json.dumps({"facts": facts})}]}

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("PREQUAL_MODEL", raising=False)
    monkeypatch.setattr(extract_llm, "_call", fake_call)
    card = run(data, "northgrid-electromech", req, "llm")
    row = next(r for r in card.pillar_breakdown if r.criterion_id == "emr")
    assert row.verdict == "MISSING_EVIDENCE" and row.extracted_value is None
    assert card.overall_status == "FLAG" and card.human_action_required and card.rejected_facts == 1
    assert card.model_used == "claude-haiku-5-5"
    assert card.estimated_cost_usd == pytest.approx(6 * (1000 * 0.10 + 200 * 0.50) / 1e6)


def test_llm_failure_never_passes(data, req, monkeypatch):
    def broken(*_):
        raise extract_llm.ExtractionError("boom")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(extract_llm, "_call", broken)
    card = run(data, "northgrid-electromech", req, "llm")
    assert card.overall_status == "FLAG" and card.composite_score == 0


def test_corrupt_and_empty_packets(tmp_path, req):
    (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
    card = evaluate(tmp_path, req, "offline")
    assert card.overall_status == "FLAG" and len(card.missing_documents) >= 6 and card.warnings


# ---------- MCP tool ----------
def test_mcp_tool(data, req, monkeypatch):
    import mcp_server
    monkeypatch.setenv("PREQUAL_ALLOWED_ROOT", str(data / "vendors"))
    monkeypatch.setenv("PREQUAL_MODE", "offline")
    card = mcp_server.evaluate_vendor_prequal("voltline-engineering", req.model_dump_json())
    assert card.overall_status == "FAIL"
    with pytest.raises(ValueError):
        mcp_server.evaluate_vendor_prequal("../..", req.model_dump_json())
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert [t.name for t in tools] == ["evaluate_vendor_prequal"]


# ---------- web app ----------
@pytest.fixture
def client(data, tmp_path, monkeypatch):
    from server import create_app
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    shutil.copytree(data, tmp_path / "d")
    return create_app(tmp_path / "d").test_client()


HDR = {"X-Prequal": "1"}


def test_web_flow(client):
    boot = client.get("/api/bootstrap").get_json()
    assert len(boot["vendors"]) == 6
    url = "/api/vendors/apex-mep-works/decision"
    body = {"decision": "approved", "reviewer": "R"}
    assert client.post(url, json=body, headers=HDR).status_code == 400  # needs a reason
    assert client.post(url, json={**body, "note": "waiver"}, headers=HDR).status_code == 200
    new = {**boot["requirements"], "contract_value": 900000000}
    assert client.put("/api/requirements", json=new, headers=HDR).status_code == 200
    assert client.post(url, json={**body, "note": "x"}, headers=HDR).status_code == 400  # outdated


def test_web_guards(client):
    assert client.post("/api/vendors/apex-mep-works/evaluate", json={}).status_code == 403
    assert client.get("/api/bootstrap", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/vendors/apex-mep-works/files/..%2F..%2Fproject_requirements.json").status_code == 404
    bad = client.post("/api/vendors", headers=HDR, content_type="multipart/form-data",
                      data={"name": "x", "files": (io.BytesIO(b"<html>"), "a.html")})
    assert bad.status_code == 400
