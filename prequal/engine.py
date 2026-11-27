"""Orchestration: read, extract, verify, apply rules, score, and measure."""
import os
import time
from datetime import date
from pathlib import Path

from . import extract_llm, extract_offline
from .ingest import MANDATORY, load_packet
from .models import PILLARS, ProjectRequirements, VendorScorecard
from .rules import Evaluation, worst
from .verify import verify

OFFLINE_MODEL = "offline-rules-v1 (no LLM)"
POINTS = {"PASS": 1.0, "FLAG": 0.5, "MISSING_EVIDENCE": 0.0, "FAIL": 0.0}
MODES = ("auto", "offline", "llm")


def score(rows, overall: str) -> int:
    """Each pillar is worth 25. A failed vendor is capped at 49 so the number never contradicts the verdict."""
    total = 0.0
    for pillar in PILLARS:
        mine = [POINTS[r.verdict] for r in rows if r.pillar == pillar]
        total += 25 * (sum(mine) / len(mine)) if mine else 0
    value = int(total + 0.5)
    if overall == "FAIL":
        return min(value, 49)
    return min(value, 99) if overall == "FLAG" else value


def evaluate(folder: str | Path, requirements: ProjectRequirements, mode: str = "auto") -> VendorScorecard:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    started = time.perf_counter()
    folder = Path(folder)
    documents, warnings = load_packet(folder)
    if mode == "auto":
        mode = "llm" if os.environ.get("ANTHROPIC_API_KEY") else "offline"
    if mode == "llm":
        facts, usage, extraction_warnings = extract_llm.extract(documents)
        warnings += extraction_warnings
        model = usage["model"]
    else:
        facts = extract_offline.extract(documents)
        usage = {"input_tokens": 0, "output_tokens": 0, "cost": 0.0}
        model = OFFLINE_MODEL

    verify(facts, documents)
    today = requirements.evaluation_date or date.today()
    evaluation = Evaluation(facts, documents, requirements, today)
    rows = evaluation.run()
    warnings += evaluation.adverse_sweep()
    rejected = sum(not f.verified for f in facts)
    if rejected:
        warnings.append(f"{rejected} extracted value(s) failed the citation check and were discarded.")

    present = {d.doc_type for d in documents}
    missing = [label for key, label in MANDATORY.items() if key not in present]
    financial_years = {r for r in requirements.required_financial_years}
    audited = {y for y, (ok, _) in evaluation.audit_state().items() if ok}
    missing += [f"Audited financial statement {y}" for y in sorted(financial_years - audited)]

    pillar_status = {p: worst([r.verdict for r in rows if r.pillar == p]) for p in PILLARS}
    if any(r.verdict == "FAIL" for r in rows):
        overall = "FAIL"
    elif missing or warnings or any(r.verdict != "PASS" for r in rows):
        overall = "FLAG"
    else:
        overall = "PASS"

    licensed = next((f.value_text for f in facts if f.verified and f.field == "license.entity_name"), None)
    other = next((f.value_text for f in facts if f.verified and f.field.endswith(".entity_name")), None)
    return VendorScorecard(
        vendor_name=licensed or other or folder.name,
        overall_status=overall,
        composite_score=score(rows, overall),
        pillar_breakdown=rows,
        pillar_status=pillar_status,
        missing_documents=missing,
        human_action_required=overall != "PASS",
        model_used=model,
        latency_seconds=round(time.perf_counter() - started, 3),
        estimated_cost_usd=round(usage["cost"], 6),
        input_tokens=usage["input_tokens"],
        output_tokens=usage["output_tokens"],
        documents=[{"filename": d.filename, "type": MANDATORY.get(d.doc_type, "Unrecognised"),
                    "pages": len(d.pages)} for d in documents],
        warnings=warnings,
        timeline=evaluation.timeline,
        evaluation_date=today,
        rejected_facts=rejected,
    )
