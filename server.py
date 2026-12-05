"""FastMCP Gateway (server.py) for Kaya Vendor Pre-Qualification Specialist.

Exposes MCP tools:
  - prequalify_vendor
  - evaluate_vendor_pool
  - resubmit_documents
  - get_finding_evidence
  - list_policies
  - audit_licensing / audit_safety / audit_bonding / audit_insurance / audit_litigation

Flags:
  --http   Run Streamable HTTP transport on 0.0.0.0:8000
  --local  Air-gapped mode: no outbound sockets, local/deterministic LLM, local registries only
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT.parent / ".env")
    load_dotenv(_ROOT / ".env")
except ImportError:
    pass

try:
    from fastmcp import FastMCP
except ImportError:
    try:
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError:
        from mcp.server.fastmcp import FastMCP

from agents.prequal import run_prequalification
from core.deep_audit import run_deep_audit
from core.local_runtime import LocalModelNotConnectedError, check_local_connection, load_runtime_config
from core.policy_engine import list_available_policies, load_policy
from core.registry.mock import seed_mock_db
from core.runstore import RunStore
from schemas import PoolEvaluationReport, RuntimeConfig, TelemetryMeta

_LOCAL_FLAG = "--local" in sys.argv or os.environ.get("KAYA_LOCAL_MODE", "0") == "1"

# Ensure local mock registry is seeded at startup
seed_mock_db()

mcp = FastMCP(
    "Kaya-Vendor-Prequal",
    instructions=(
        "Vendor Pre-Qualification Specialist for Mission-Critical Data Center Procurement. "
        "Extraction is separated from deterministic policy verdicts; every finding is citation-grounded."
    ),
)

_RISK_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "BLOCKED": 3}


def _materialize_packet(packet: list[str] | list[dict[str, str]]) -> list[str]:
    """Accept file paths or {filename, base64} dicts."""
    paths: list[str] = []
    for item in packet:
        if isinstance(item, str):
            paths.append(item)
        elif isinstance(item, dict) and "base64" in item:
            fname = Path(item.get("filename", "upload.pdf")).name
            tmp_dir = Path(tempfile.mkdtemp(prefix="kaya_pkt_"))
            dest = tmp_dir / fname
            dest.write_bytes(base64.b64decode(item["base64"]))
            paths.append(str(dest))
    return paths


@mcp.tool()
def prequalify_vendor(
    vendor_id: str,
    vendor_legal_name: str,
    packet: list[str] | list[dict[str, str]],
    policy_id: str = "us_datacenter_480v_v1",
    project_context: dict[str, Any] | None = None,
    runtime_mode: str = "cloud",
    deep_audit: bool = False,
) -> dict[str, Any]:
    """Run Stages 1–6 pre-qualification audit on a single vendor packet."""
    paths = _materialize_packet(packet)
    cfg = load_runtime_config()
    effective_mode = "local" if _LOCAL_FLAG else ("local" if runtime_mode == "local" else "cloud")
    cfg.mode = effective_mode  # type: ignore[assignment]
    try:
        report = run_prequalification(
            vendor_id=vendor_id,
            vendor_legal_name=vendor_legal_name,
            packet_paths=paths,
            policy_id=policy_id,
            project_context=project_context,
            runtime_config=cfg,
            deep_audit=(False if effective_mode == "local" else deep_audit),
        )
        return report.model_dump(mode="json")
    except LocalModelNotConnectedError as exc:
        return exc.payload


@mcp.tool()
def check_local_runtime_status(base_url: str = "") -> dict[str, Any]:
    """Check whether a local OpenAI-compatible runtime (Ollama/LM Studio) is connected."""
    cfg = load_runtime_config()
    st = check_local_connection(base_url or cfg.local_base_url, cfg.local_model)
    return st.model_dump(mode="json")


@mcp.tool()
def run_vendor_deep_audit(
    vendor_name: str,
    state: str = "",
    city: str = "",
    license_number: str = "",
) -> dict[str, Any]:
    """Run Cloud-Only Deep Web Research for a vendor (auto-blocked in --local mode)."""
    cfg = load_runtime_config()
    if _LOCAL_FLAG:
        cfg.mode = "local"
    res = run_deep_audit(
        vendor_name=vendor_name,
        state=state or None,
        city=city or None,
        license_number=license_number or None,
        runtime_config=cfg,
    )
    return res.model_dump(mode="json")


@mcp.tool()
def evaluate_vendor_pool(
    packets: list[dict[str, Any]],
    policy_id: str = "us_datacenter_480v_v1",
    project_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate a pool of vendors concurrently, ordered by risk_tier then flag count (no price ranking).

    Each item in `packets` must have: vendor_id, vendor_legal_name, packet (paths or base64 list).
    """
    started = time.perf_counter()
    _, policy_hash = load_policy(policy_id)

    def _eval_one(entry: dict[str, Any]):
        paths = _materialize_packet(entry.get("packet", []))
        return run_prequalification(
            vendor_id=entry["vendor_id"],
            vendor_legal_name=entry.get("vendor_legal_name", entry["vendor_id"]),
            packet_paths=paths,
            policy_id=policy_id,
            project_context=project_context,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(_eval_one, packets))

    eligible = [r for r in reports if r.eligible_for_award]
    eligible.sort(key=lambda r: (
        _RISK_ORDER.get(r.risk_tier, 99),
        sum(1 for f in r.findings if f.status == "FLAG"),
    ))

    dq_or_held = [
        {
            "vendor_id": r.vendor_id,
            "vendor_legal_name": r.vendor_legal_name,
            "verdict": r.verdict,
            "reasons": [f.rationale for f in r.findings + r.integrity_findings if f.status in ("FAIL", "HOLD")],
            "missing_documents": r.missing_documents,
        }
        for r in reports
        if not r.eligible_for_award
    ]

    pool_report = PoolEvaluationReport(
        policy_id=policy_id,
        policy_hash=policy_hash,
        reports=reports,
        eligible_vendors=[r.vendor_id for r in eligible],
        disqualified_or_held=dq_or_held,
        telemetry=TelemetryMeta(
            mode="cloud",
            model=reports[0].telemetry.model if reports else "gemini-3.5-flash-lite",
            prompt_tokens=sum(r.telemetry.prompt_tokens for r in reports),
            completion_tokens=sum(r.telemetry.completion_tokens for r in reports),
            usd=round(sum(r.telemetry.usd for r in reports), 6),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            policy_hash=policy_hash,
        ),
    )
    return pool_report.model_dump(mode="json")


@mcp.tool()
def resubmit_documents(
    run_id: str,
    new_docs: list[str] | list[dict[str, str]],
) -> dict[str, Any]:
    """Append new documents to an existing run_id, emit a new versioned report, and return the diff."""
    store = RunStore()
    prior = store.get_run(run_id)
    if prior is None:
        raise ValueError(f"Unknown run_id: {run_id}")

    prior_report = prior["report"]
    merged_paths = list(prior["packet_paths"]) + _materialize_packet(new_docs)
    new_report = run_prequalification(
        vendor_id=prior_report.vendor_id,
        vendor_legal_name=prior_report.vendor_legal_name,
        packet_paths=merged_paths,
        project_context=prior["project_context"],
        runstore=store,
        version=prior["version"] + 1,
        prior_run_id=run_id,
    )

    diff = {
        "prior_verdict": prior_report.verdict,
        "new_verdict": new_report.verdict,
        "prior_missing_documents": prior_report.missing_documents,
        "new_missing_documents": new_report.missing_documents,
        "resolved_documents": sorted(set(prior_report.missing_documents) - set(new_report.missing_documents)),
    }
    return {"report": new_report.model_dump(mode="json"), "diff": diff}


@mcp.tool()
def get_finding_evidence(run_id: str, finding_id: str) -> dict[str, Any]:
    """Retrieve citation, bounding-box coordinates, and registry evidence for a finding."""
    store = RunStore()
    rec = store.get_run(run_id)
    if rec is None:
        raise ValueError(f"Unknown run_id: {run_id}")
    report = rec["report"]
    all_findings = report.findings + report.integrity_findings
    target = next((f for f in all_findings if f.finding_id == finding_id), None)
    if target is None:
        raise ValueError(f"Finding {finding_id} not found in run {run_id}")
    return {
        "run_id": run_id,
        "finding": target.model_dump(mode="json"),
        "citations": [c.model_dump(mode="json") for c in target.citations],
    }


@mcp.tool()
def list_policies() -> list[dict[str, str]]:
    """List all available pre-qualification policies with their SHA-256 hashes."""
    return list_available_policies()


def _audit_single_pillar(
    pillar: str,
    vendor_id: str,
    vendor_legal_name: str,
    packet: list[str],
    policy_id: str,
    project_context: dict[str, Any] | None,
) -> dict[str, Any]:
    report = run_prequalification(
        vendor_id=vendor_id,
        vendor_legal_name=vendor_legal_name,
        packet_paths=packet,
        policy_id=policy_id,
        project_context=project_context,
    )
    return {
        "run_id": report.run_id,
        "vendor_id": report.vendor_id,
        "pillar": pillar,
        "pillar_status": report.pillar_status.get(pillar, "HOLD"),
        "findings": [f.model_dump(mode="json") for f in report.findings if f.pillar == pillar],
        "rfis": [r.model_dump(mode="json") for r in report.rfis if r.pillar == pillar],
        "telemetry": report.telemetry.model_dump(mode="json"),
    }


@mcp.tool()
def audit_licensing(vendor_id: str, vendor_legal_name: str, packet: list[str], policy_id: str = "us_datacenter_480v_v1", project_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Single-pillar audit: Licensing & Debarment."""
    return _audit_single_pillar("LICENSING", vendor_id, vendor_legal_name, packet, policy_id, project_context)


@mcp.tool()
def audit_safety(vendor_id: str, vendor_legal_name: str, packet: list[str], policy_id: str = "us_datacenter_480v_v1", project_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Single-pillar audit: Safety (EMR, TRIR, OSHA 300A)."""
    return _audit_single_pillar("SAFETY", vendor_id, vendor_legal_name, packet, policy_id, project_context)


@mcp.tool()
def audit_bonding(vendor_id: str, vendor_legal_name: str, packet: list[str], policy_id: str = "us_datacenter_480v_v1", project_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Single-pillar audit: Financial & Bonding."""
    return _audit_single_pillar("FINANCIAL_BONDING", vendor_id, vendor_legal_name, packet, policy_id, project_context)


@mcp.tool()
def audit_insurance(vendor_id: str, vendor_legal_name: str, packet: list[str], policy_id: str = "us_datacenter_480v_v1", project_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Single-pillar audit: Insurance (ACORD 25 & Endorsements)."""
    return _audit_single_pillar("INSURANCE", vendor_id, vendor_legal_name, packet, policy_id, project_context)


@mcp.tool()
def audit_litigation(vendor_id: str, vendor_legal_name: str, packet: list[str], policy_id: str = "us_datacenter_480v_v1", project_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Single-pillar audit: Litigation & Experience."""
    return _audit_single_pillar("LITIGATION_EXPERIENCE", vendor_id, vendor_legal_name, packet, policy_id, project_context)


if __name__ == "__main__":
    if "--http" in sys.argv:
        mcp_host = os.environ.get("MCP_HOST", "0.0.0.0")
        mcp_port = int(os.environ.get("MCP_PORT", "8000"))
        mcp.run(transport="streamable-http", host=mcp_host, port=mcp_port)
    else:
        mcp.run()
