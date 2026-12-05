"""Stage 5: Policy & Rule Engine (core/policy_engine.py).

Policy is data (JSON). Python contains no hardcoded thresholds.
Changing a policy JSON re-decides instantly from cached facts with zero LLM calls.

Evaluation order per rule:
  1. Fact missing -> on_missing
  2. Fact not VERIFIED/CORRECTED_PAGE -> on_unverified (HOLD)
  3. Registry required but status != FOUND -> HOLD
  4. Compare -> PASS, or on_violation

Verdict precedence:
  any verified FAIL -> FAIL
  else any HOLD     -> HOLD_FOR_HUMAN
  else any FLAG     -> FLAG
  else              -> PASS
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from core.confidence import compute_fact_confidence, compute_report_confidence
from schemas import (
    EvidenceStatus,
    Fact,
    Finding,
    PillarStatus,
    ProjectContext,
    RFI,
    RiskTier,
    Verdict,
)

_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY_PATH = _ROOT / "config" / "policy_us_datacenter_480v.json"


def load_policy(policy_id_or_path: str | Path | None = None) -> tuple[dict[str, Any], str]:
    """Load policy JSON and compute its deterministic SHA-256 hash."""
    if policy_id_or_path is None:
        path = DEFAULT_POLICY_PATH
    else:
        p = Path(policy_id_or_path)
        if p.is_file():
            path = p
        else:
            candidate = _ROOT / "config" / f"{policy_id_or_path}.json"
            if candidate.is_file():
                path = candidate
            else:
                path = DEFAULT_POLICY_PATH
    raw = path.read_text(encoding="utf-8")
    policy = json.loads(raw)
    canonical = json.dumps(policy, sort_keys=True, separators=(",", ":"))
    policy_hash = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return policy, policy_hash


def list_available_policies() -> list[dict[str, str]]:
    config_dir = _ROOT / "config"
    out: list[dict[str, str]] = []
    if not config_dir.is_dir():
        return out
    for p in sorted(config_dir.glob("*.json")):
        pol, h = load_policy(p)
        out.append({
            "policy_id": pol.get("policy_id", p.stem),
            "name": pol.get("name", p.stem),
            "policy_hash": h,
            "path": str(p),
        })
    return out


def _resolve_ref(
    raw_ref: Any,
    policy: dict[str, Any],
    context: ProjectContext,
    multiplier: float = 1.0,
) -> Any:
    if isinstance(raw_ref, str) and raw_ref.startswith("$"):
        if raw_ref == "$package_value_usd":
            val = context.package_value_usd
        elif raw_ref == "$mobilization_date":
            return context.mobilization_date
        elif raw_ref == "$evaluation_date":
            return context.evaluation_date or date.today().isoformat()
        elif raw_ref.startswith("$policy.constants."):
            key = raw_ref.split("$policy.constants.", 1)[1]
            val = policy.get("constants", {}).get(key)
        else:
            val = raw_ref
        if isinstance(val, (int, float)) and multiplier != 1.0:
            return val * multiplier
        return val
    if isinstance(raw_ref, (int, float)) and multiplier != 1.0:
        return raw_ref * multiplier
    return raw_ref


def _to_date(val: Any) -> date | None:
    if isinstance(val, date):
        return val
    if not val:
        return None
    try:
        return datetime.strptime(str(val)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _compare(op: str, actual: Any, ref: Any, buffer_days: int = 0) -> bool:
    if op == "exists":
        return actual is not None and str(actual).strip() != ""
    if op == "==":
        if isinstance(ref, bool):
            return bool(actual) is ref
        return actual == ref
    if op == "!=":
        return actual != ref
    if op == "in":
        return actual in ref
    if op == "not_in":
        return actual not in ref
    if op == "regex":
        return re.search(str(ref), str(actual), re.IGNORECASE) is not None
    if op in (">=", "<="):
        try:
            a_num = float(actual)
            r_num = float(ref)
            return a_num >= r_num if op == ">=" else a_num <= r_num
        except (TypeError, ValueError):
            return False
    if op == "date_not_before":
        d_act = _to_date(actual)
        d_ref = _to_date(ref)
        if d_act is None or d_ref is None:
            return False
        return d_act >= d_ref
    if op == "within_days":
        # Passes if actual date is at least `buffer_days` AFTER ref date
        d_act = _to_date(actual)
        d_ref = _to_date(ref)
        if d_act is None or d_ref is None:
            return False
        return d_act >= (d_ref + timedelta(days=buffer_days))
    return False


def _when_matches(when: dict[str, Any] | None, fact_map: dict[str, Fact], context: ProjectContext) -> bool:
    if not when:
        return True
    f_name = when.get("field", "")
    if f_name == "project.trade":
        actual = context.trade
    else:
        f = fact_map.get(f_name)
        actual = f.value if f else None
    return _compare(when.get("op", "=="), actual, when.get("ref"))


def _render_rfi(template: str, ref: Any) -> str:
    if not template:
        return ""
    try:
        return template.format(ref=ref)
    except Exception:
        return template.replace("{ref}", str(ref))


def evaluate_policy(
    facts: list[Fact],
    policy: dict[str, Any],
    policy_hash: str,
    context: ProjectContext,
    integrity_findings: list[Finding] | None = None,
    missing_documents: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate all policy rules deterministically against the Fact store."""
    fact_map: dict[str, Fact] = {f.key: f for f in facts}
    findings: list[Finding] = []
    rfis: list[RFI] = []

    for idx, rule in enumerate(policy.get("rules", []), 1):
        if not _when_matches(rule.get("when"), fact_map, context):
            continue

        rule_id = rule["id"]
        pillar = rule["pillar"]
        field_key = rule["field"]
        op = rule["op"]
        multiplier = float(rule.get("multiplier", 1.0))
        ref_val = _resolve_ref(rule.get("ref"), policy, context, multiplier=multiplier)
        buffer_days = int(rule.get("buffer_days", 0))
        requires_reg = bool(rule.get("requires_registry", False))
        reg_fact_key = rule.get("registry_fact", "")

        fact = fact_map.get(field_key)
        conf = compute_fact_confidence(fact)

        # 1. Fact missing
        if fact is None or fact.evidence_status == "MISSING" or fact.value is None:
            status: PillarStatus = rule.get("on_missing", "HOLD")
            findings.append(Finding(
                finding_id=f"F-{idx:03d}-{rule_id}",
                rule_id=rule_id,
                pillar=pillar,
                description=rule.get("description", rule_id),
                status=status,
                severity="BLOCKING" if status in ("FAIL", "HOLD") else ("WARNING" if status == "FLAG" else "INFO"),
                field=field_key,
                actual_value=None,
                expected_rule=f"{op} {ref_val}",
                evidence_status=fact.evidence_status if fact else "MISSING",
                confidence=conf,
                citations=fact.citations if fact else [],
                policy_hash=policy_hash,
                rationale=f"Required field '{field_key}' is missing from packet.",
            ))
            if status in ("HOLD", "FLAG", "FAIL") and rule.get("rfi_template"):
                rfis.append(RFI(
                    rule_id=rule_id,
                    pillar=pillar,
                    text=_render_rfi(rule["rfi_template"], ref_val),
                    priority="HIGH" if status in ("FAIL", "HOLD") else "MEDIUM",
                ))
            continue

        # 2. Fact not VERIFIED / CORRECTED_PAGE -> HOLD
        if fact.evidence_status not in ("VERIFIED", "CORRECTED_PAGE"):
            status = rule.get("on_unverified", "HOLD")
            findings.append(Finding(
                finding_id=f"F-{idx:03d}-{rule_id}",
                rule_id=rule_id,
                pillar=pillar,
                description=rule.get("description", rule_id),
                status=status,
                severity="BLOCKING" if status in ("FAIL", "HOLD") else "WARNING",
                field=field_key,
                actual_value=fact.value,
                expected_rule=f"{op} {ref_val}",
                evidence_status=fact.evidence_status,
                confidence=conf,
                citations=fact.citations,
                policy_hash=policy_hash,
                rationale=f"Field '{field_key}' could not be verified ({fact.evidence_status}); escalating.",
            ))
            if rule.get("rfi_template"):
                rfis.append(RFI(
                    rule_id=rule_id,
                    pillar=pillar,
                    text=_render_rfi(rule["rfi_template"], ref_val),
                    priority="HIGH",
                ))
            continue

        # 3. Registry required but not FOUND -> HOLD
        if requires_reg and reg_fact_key:
            reg_fact = fact_map.get(reg_fact_key)
            reg_status = reg_fact.value if reg_fact else "UNAVAILABLE"
            if reg_status != "FOUND":
                findings.append(Finding(
                    finding_id=f"F-{idx:03d}-{rule_id}",
                    rule_id=rule_id,
                    pillar=pillar,
                    description=rule.get("description", rule_id),
                    status="HOLD",
                    severity="BLOCKING",
                    field=field_key,
                    actual_value=fact.value,
                    expected_rule=f"{op} {ref_val} (registry=FOUND)",
                    evidence_status="REGISTRY_UNAVAILABLE" if reg_status == "UNAVAILABLE" else fact.evidence_status,
                    confidence=min(conf, 0.30),
                    citations=fact.citations + (reg_fact.citations if reg_fact else []),
                    policy_hash=policy_hash,
                    rationale=f"Registry corroboration '{reg_fact_key}' returned {reg_status}; cannot auto-clear.",
                ))
                rfis.append(RFI(
                    rule_id=rule_id,
                    pillar=pillar,
                    text=_render_rfi(rule.get("rfi_template", "Verify registration with issuing authority."), ref_val),
                    priority="HIGH",
                ))
                continue

        # 4. Deterministic comparison
        passed = _compare(op, fact.value, ref_val, buffer_days=buffer_days)
        if passed:
            findings.append(Finding(
                finding_id=f"F-{idx:03d}-{rule_id}",
                rule_id=rule_id,
                pillar=pillar,
                description=rule.get("description", rule_id),
                status="PASS",
                severity="INFO",
                field=field_key,
                actual_value=fact.value,
                expected_rule=f"{op} {ref_val}",
                evidence_status=fact.evidence_status,
                confidence=conf,
                citations=fact.citations,
                policy_hash=policy_hash,
                rationale=f"Verified value {fact.value!r} satisfies {op} {ref_val!r}.",
            ))
        else:
            v_status: PillarStatus = rule.get("on_violation", "FAIL")
            findings.append(Finding(
                finding_id=f"F-{idx:03d}-{rule_id}",
                rule_id=rule_id,
                pillar=pillar,
                description=rule.get("description", rule_id),
                status=v_status,
                severity="BLOCKING" if v_status in ("FAIL", "HOLD") else "WARNING",
                field=field_key,
                actual_value=fact.value,
                expected_rule=f"{op} {ref_val}",
                evidence_status=fact.evidence_status,
                confidence=conf,
                citations=fact.citations,
                policy_hash=policy_hash,
                rationale=f"Verified value {fact.value!r} violates rule ({op} {ref_val!r}).",
            ))
            if rule.get("rfi_template"):
                rfis.append(RFI(
                    rule_id=rule_id,
                    pillar=pillar,
                    text=_render_rfi(rule["rfi_template"], ref_val),
                    priority="HIGH" if v_status in ("FAIL", "HOLD") else "MEDIUM",
                ))

    # Merge integrity findings & missing-doc check into verdict precedence
    all_findings_for_verdict = list(findings) + list(integrity_findings or [])

    # Pillar status map
    pillars = ["LICENSING", "SAFETY", "FINANCIAL_BONDING", "INSURANCE", "LITIGATION_EXPERIENCE"]
    _prio = {"PASS": 0, "FLAG": 1, "HOLD": 2, "FAIL": 3}
    pillar_status: dict[str, PillarStatus] = {}
    for p in pillars:
        p_rows = [f.status for f in findings if f.pillar == p]
        pillar_status[p] = max(p_rows, key=_prio.__getitem__) if p_rows else "HOLD"

    has_fail = any(f.status == "FAIL" for f in all_findings_for_verdict)
    has_hold = any(f.status == "HOLD" for f in all_findings_for_verdict) or bool(missing_documents)
    has_flag = any(f.status == "FLAG" for f in all_findings_for_verdict)

    if has_fail:
        verdict: Verdict = "FAIL"
        risk_tier: RiskTier = "BLOCKED"
    elif has_hold:
        verdict = "HOLD_FOR_HUMAN"
        risk_tier = "HIGH"
    elif has_flag:
        verdict = "FLAG"
        risk_tier = "MEDIUM"
    else:
        verdict = "PASS"
        risk_tier = "LOW"

    eligible_for_award = verdict in ("PASS", "FLAG")

    bond_fact = fact_map.get("bond.single_project_limit_usd")
    max_bondable = (
        float(bond_fact.value)
        if bond_fact and bond_fact.evidence_status in ("VERIFIED", "CORRECTED_PAGE") and bond_fact.value is not None
        else None
    )

    return {
        "verdict": verdict,
        "eligible_for_award": eligible_for_award,
        "risk_tier": risk_tier,
        "pillar_status": pillar_status,
        "findings": findings,
        "rfis": rfis,
        "requires_human_review": verdict in ("HOLD_FOR_HUMAN", "FLAG", "FAIL"),
        "confidence": compute_report_confidence(all_findings_for_verdict),
        "max_bondable_package_usd": max_bondable,
    }
