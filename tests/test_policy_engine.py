"""Unit tests for Stage 5 Policy & Rule Engine (core/policy_engine.py)."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.policy_engine import evaluate_policy, load_policy
from schemas import Citation, Fact, ProjectContext


def _fact(key: str, val, status: str = "VERIFIED", source: str = "PDF") -> Fact:
    return Fact(
        key=key,
        value=val,
        evidence_status=status,
        source=source,
        citations=[Citation(source=source, doc_id="d1", filename="doc.pdf", page_no=1, quote=str(val), evidence_status=status)],
        llm_confidence=0.95,
    )


def _clean_facts() -> list[Fact]:
    return [
        _fact("license.status", "ACTIVE"),
        _fact("license.expiry_date", "2029-03-31"),
        _fact("registry.license", "FOUND", source="REGISTRY"),
        _fact("registry.debarment", "FOUND", source="REGISTRY"),
        _fact("registry.debarment_hit", False, source="REGISTRY"),
        _fact("registry.osha", "FOUND", source="REGISTRY"),
        _fact("registry.osha_willful_or_fatality", False, source="REGISTRY"),
        _fact("safety.emr_latest", 0.96),
        _fact("safety.trir_latest", 0.72),
        _fact("bond.single_project_limit_usd", 15_000_000.0),
        _fact("bond.aggregate_limit_usd", 30_000_000.0),
        _fact("insurance.cgl_per_occurrence_usd", 2_000_000.0),
        _fact("insurance.umbrella_usd", 10_000_000.0),
        _fact("insurance.expiry_date", "2028-06-30"),
        _fact("insurance.additional_insured_present", True),
        _fact("litigation.unresolved_judgment_usd", 0.0),
        _fact("experience.comparable_projects_count", 5),
    ]


def test_clean_packet_passes_with_emr_096():
    policy, p_hash = load_policy()
    ctx = ProjectContext()
    res = evaluate_policy(_clean_facts(), policy, p_hash, ctx)
    assert res["verdict"] == "PASS"
    assert res["risk_tier"] == "LOW"
    assert res["eligible_for_award"] is True


def test_missing_additional_insured_flags_vendor_b():
    policy, p_hash = load_policy()
    ctx = ProjectContext()
    facts = [f for f in _clean_facts() if f.key != "insurance.additional_insured_present"]
    facts.append(_fact("insurance.additional_insured_present", False))
    res = evaluate_policy(facts, policy, p_hash, ctx)
    assert res["verdict"] == "FLAG"
    assert res["risk_tier"] == "MEDIUM"
    assert res["eligible_for_award"] is True
    assert any(r.rule_id == "COI_ADDL_INSURED" for r in res["rfis"])


def test_unverified_fact_forces_hold_never_fail_or_pass():
    policy, p_hash = load_policy()
    ctx = ProjectContext()
    facts = [f for f in _clean_facts() if f.key != "bond.single_project_limit_usd"]
    facts.append(_fact("bond.single_project_limit_usd", 1_000_000.0, status="UNVERIFIED"))
    res = evaluate_policy(facts, policy, p_hash, ctx)
    assert res["verdict"] == "HOLD_FOR_HUMAN"
    assert res["eligible_for_award"] is False


def test_policy_mutation_redecides_instantly():
    policy, p_hash = load_policy()
    ctx = ProjectContext()
    facts = _clean_facts()

    # Tightening EMR cap in policy JSON flips PASS -> FAIL with zero LLM call
    strict_policy = copy.deepcopy(policy)
    strict_policy["constants"]["emr_cap"] = 0.90
    res = evaluate_policy(facts, strict_policy, "sha256:strict", ctx)
    assert res["verdict"] == "FAIL"
    assert res["risk_tier"] == "BLOCKED"
    assert res["eligible_for_award"] is False
