"""Vendor Pre-Qualification Specialist — Stages 1–6 Orchestrator (agents/prequal.py).

Pipeline:
  [1 INGEST]      parse -> OCR fallback -> hidden-text/injection scan -> classify -> completeness
  [2 EXTRACT]     llm_router (cloud | local) -> Pydantic JSON per doc type (cached)
  [3 VERIFY]      locate quote -> value-from-quote -> digit-exact -> bbox
  [4 CORROBORATE] registry adapters (FOUND | NOT_FOUND | UNAVAILABLE) + cross-doc forensics
  [5 DECIDE]      fact store -> rule engine (policy JSON) -> findings -> verdict + RFIs
  [6 EMIT]        PrequalificationReport + BidGateHandoff + computed confidence + TelemetryMeta
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from core.classifier import audit_completeness
from core.deep_audit import run_deep_audit
from core.forensics import run_forensics
from core.llm_router import extract_packet
from core.local_runtime import load_runtime_config
from core.parser import ingest_packet
from core.policy_engine import evaluate_policy, load_policy
from core.registry.base import CompositeRegistry, RegistryAdapter
from core.registry.csv_upload import CSVRegistryAdapter
from core.registry.mock import MockSQLiteRegistry
from core.runstore import RunStore
from core.verifier import verify_extracted_fields
from schemas import (
    BidGateHandoff,
    Citation,
    DeepAuditReport,
    Fact,
    PrequalificationReport,
    ProjectContext,
    RuntimeConfig,
    TelemetryMeta,
)


def _build_registry(csv_dir: str | Path | None = None) -> CompositeRegistry:
    adapters: list[RegistryAdapter] = [MockSQLiteRegistry()]
    if csv_dir and Path(csv_dir).is_dir():
        adapters.append(CSVRegistryAdapter(csv_dir))
    return CompositeRegistry(adapters)


def _merge_facts(facts: list[Fact]) -> list[Fact]:
    """Keep the best fact per key (prefer VERIFIED > CORRECTED_PAGE > UNVERIFIED > MISSING)."""
    prio = {"VERIFIED": 4, "CORRECTED_PAGE": 3, "REGISTRY_UNAVAILABLE": 2, "UNVERIFIED": 1, "MISSING": 0}
    best: dict[str, Fact] = {}
    for f in facts:
        if f.key not in best or prio.get(f.evidence_status, 0) > prio.get(best[f.key].evidence_status, 0):
            best[f.key] = f
    return list(best.values())


def run_prequalification(
    vendor_id: str,
    vendor_legal_name: str,
    packet_paths: list[str | Path],
    policy_id: str | None = None,
    project_context: ProjectContext | dict[str, Any] | None = None,
    runstore: RunStore | None = None,
    version: int = 1,
    prior_run_id: str | None = None,
    bypass_cache: bool = False,
    runtime_config: RuntimeConfig | None = None,
    deep_audit: bool = False,
) -> PrequalificationReport:
    """Execute Stages 1–6 and persist the versioned report in RunStore."""
    started = time.perf_counter()
    cfg = runtime_config or load_runtime_config()
    ctx = (
        project_context
        if isinstance(project_context, ProjectContext)
        else ProjectContext.model_validate(project_context or {})
    )
    policy, policy_hash = load_policy(policy_id)
    store = runstore or RunStore()

    # ── Stage 1: Ingest ────────────────────────────────────────────────
    pages, integrity_findings, packet_sha256 = ingest_packet(packet_paths)
    missing_docs = audit_completeness(pages, policy.get("required_documents", []))

    # ── Stage 2: Constrained Extraction (Cloud or Local) ───────────────
    extracted, llm_meta = extract_packet(
        pages, runstore=store, bypass_cache=bypass_cache, runtime_config=cfg
    )

    # ── Stage 3: Grounding Gate ────────────────────────────────────────
    pdf_facts, verification_failures = verify_extracted_fields(
        extracted, pages, locale=ctx.locale
    )
    facts = _merge_facts(pdf_facts)
    fact_map = {f.key: f for f in facts}

    # Resolve vendor legal name from verified license/COI if available
    resolved_name = vendor_legal_name
    for name_key in ("license.holder_legal_name", "insurance.named_insured", "bond.bonded_principal"):
        nf = fact_map.get(name_key)
        if nf and nf.evidence_status in ("VERIFIED", "CORRECTED_PAGE") and nf.value:
            resolved_name = str(nf.value)
            break

    # ── Stage 4a: Registry Corroboration ───────────────────────────────
    registry = _build_registry()
    lic_num = fact_map.get("license.number")
    lic_state = fact_map.get("license.state")
    lic_reg = registry.lookup("license", {
        "license_number": lic_num.value if lic_num and lic_num.value else "",
        "state": lic_state.value if lic_state and lic_state.value else "",
        "entity_name": resolved_name,
    })
    deb_reg = registry.lookup("debarment", {"entity_name": resolved_name})
    osha_reg = registry.lookup("osha", {"entity_name": resolved_name})

    reg_facts: list[Fact] = [
        Fact(
            key="registry.license",
            value=lic_reg.status,
            evidence_status="VERIFIED" if lic_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            source="REGISTRY",
            citations=[Citation(
                source="REGISTRY",
                doc_id=lic_reg.record_id,
                filename=lic_reg.source_name,
                page_no=lic_reg.record_id,
                quote=str(lic_reg.record or lic_reg.status),
                record_id=lic_reg.record_id,
                evidence_status="VERIFIED" if lic_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            )],
            corroboration_score=1.0 if lic_reg.status == "FOUND" else 0.0,
        ),
        Fact(
            key="registry.debarment",
            value=deb_reg.status,
            evidence_status="VERIFIED" if deb_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            source="REGISTRY",
            corroboration_score=1.0 if deb_reg.status == "FOUND" else 0.0,
        ),
        Fact(
            key="registry.debarment_hit",
            value=bool((deb_reg.record or {}).get("debarment_hit", False)),
            evidence_status="VERIFIED" if deb_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            source="REGISTRY",
            citations=[Citation(
                source="REGISTRY",
                doc_id=deb_reg.record_id,
                filename=deb_reg.source_name,
                page_no=deb_reg.record_id,
                quote=str(deb_reg.record or deb_reg.status),
                record_id=deb_reg.record_id,
                evidence_status="VERIFIED" if deb_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            )],
            corroboration_score=1.0 if deb_reg.status == "FOUND" else 0.0,
        ),
        Fact(
            key="registry.osha",
            value=osha_reg.status,
            evidence_status="VERIFIED" if osha_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            source="REGISTRY",
            corroboration_score=1.0 if osha_reg.status == "FOUND" else 0.0,
        ),
        Fact(
            key="registry.osha_willful_or_fatality",
            value=bool((osha_reg.record or {}).get("willful_or_fatality", False)),
            evidence_status="VERIFIED" if osha_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            source="REGISTRY",
            citations=[Citation(
                source="REGISTRY",
                doc_id=osha_reg.record_id,
                filename=osha_reg.source_name,
                page_no=osha_reg.record_id,
                quote=str(osha_reg.record or osha_reg.status),
                record_id=osha_reg.record_id,
                evidence_status="VERIFIED" if osha_reg.status == "FOUND" else "REGISTRY_UNAVAILABLE",
            )],
            corroboration_score=1.0 if osha_reg.status == "FOUND" else 0.0,
        ),
    ]

    # ── Stage 4b: Cross-Document Forensics ─────────────────────────────
    derived_facts, forensic_findings = run_forensics(facts, ctx, license_reg=lic_reg)
    all_facts = facts + reg_facts + derived_facts

    # ── Stage 5: Policy & Rule Engine ──────────────────────────────────
    all_integrity = integrity_findings + forensic_findings
    decision = evaluate_policy(
        facts=all_facts,
        policy=policy,
        policy_hash=policy_hash,
        context=ctx,
        integrity_findings=all_integrity,
        missing_documents=missing_docs,
    )

    # ── Stage 6: Emit Canonical Report & Handoff ───────────────────────
    run_id = f"run-{uuid.uuid4().hex[:12]}"
    blocking = [f for f in decision["findings"] + all_integrity if f.status in ("FAIL", "HOLD")]
    handoff = BidGateHandoff(
        vendor_id=vendor_id,
        eligible_for_award=decision["eligible_for_award"],
        risk_tier=decision["risk_tier"],
        max_bondable_package_usd=decision["max_bondable_package_usd"],
        conditional_rfis=[r for r in decision["rfis"] if decision["eligible_for_award"]],
        blocking_findings=blocking,
        policy_hash=policy_hash,
        report_ref=run_id,
    )

    # ── Optional Cloud-Only Deep Web Research ──────────────────────────
    deep_audit_report: DeepAuditReport | None = None
    if cfg.mode == "local":
        deep_audit_report = run_deep_audit(
            vendor_name=resolved_name,
            state=str(lic_state.value) if lic_state and lic_state.value else None,
            license_number=str(lic_num.value) if lic_num and lic_num.value else None,
            runtime_config=cfg,
        )
    elif deep_audit:
        deep_audit_report = run_deep_audit(
            vendor_name=resolved_name,
            state=str(lic_state.value) if lic_state and lic_state.value else None,
            license_number=str(lic_num.value) if lic_num and lic_num.value else None,
            runtime_config=cfg,
        )

    telemetry = TelemetryMeta(
        mode=llm_meta["mode"],
        runtime_mode=llm_meta.get("runtime_mode", llm_meta["mode"]),
        model=llm_meta["model"],
        model_name=llm_meta.get("model_name", llm_meta["model"]),
        prompt_tokens=llm_meta["prompt_tokens"],
        completion_tokens=llm_meta["completion_tokens"],
        usd=llm_meta["usd"],
        estimated_cost_usd=llm_meta.get("estimated_cost_usd", llm_meta["usd"]),
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
        web_search_enabled=bool(deep_audit and cfg.mode == "cloud"),
        policy_hash=policy_hash,
        packet_sha256=packet_sha256,
    )

    report = PrequalificationReport(
        run_id=run_id,
        version=version,
        prior_run_id=prior_run_id,
        vendor_id=vendor_id,
        vendor_legal_name=resolved_name,
        verdict=decision["verdict"],
        eligible_for_award=decision["eligible_for_award"],
        risk_tier=decision["risk_tier"],
        pillar_status=decision["pillar_status"],
        findings=decision["findings"],
        missing_documents=missing_docs,
        verification_failures=verification_failures,
        integrity_findings=all_integrity,
        rfis=decision["rfis"],
        requires_human_review=decision["requires_human_review"],
        confidence=decision["confidence"],
        handoff=handoff,
        telemetry=telemetry,
        deep_audit=deep_audit_report,
        facts=all_facts,
    )

    store.save_run(report, [str(p) for p in packet_paths], ctx.model_dump(mode="json"))
    return report


def redecide_from_facts(
    facts: list[Fact],
    policy_json: dict[str, Any],
    policy_hash: str,
    context: ProjectContext,
    integrity_findings: list[Any] | None = None,
    missing_documents: list[str] | None = None,
) -> dict[str, Any]:
    """Zero-LLM re-decision from cached facts when a policy threshold changes."""
    return evaluate_policy(
        facts=facts,
        policy=policy_json,
        policy_hash=policy_hash,
        context=context,
        integrity_findings=integrity_findings,
        missing_documents=missing_documents,
    )
