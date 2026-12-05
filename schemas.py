"""Canonical Pydantic v2 contracts for Kaya Vendor Pre-Qualification Specialist.

Design principles:
  - Every fact has an evidence_status: VERIFIED, CORRECTED_PAGE, UNVERIFIED, MISSING, or REGISTRY_UNAVAILABLE.
  - Only VERIFIED (or CORRECTED_PAGE) facts can produce a PASS or a FAIL.
  - Extraction is strictly separated from decision; changing a policy re-decides from cached facts.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ── Type Aliases ───────────────────────────────────────────────────────

EvidenceStatus = Literal[
    "VERIFIED",
    "CORRECTED_PAGE",
    "UNVERIFIED",
    "MISSING",
    "REGISTRY_UNAVAILABLE",
]

Verdict = Literal["PASS", "FLAG", "FAIL", "HOLD_FOR_HUMAN"]
PillarStatus = Literal["PASS", "FLAG", "FAIL", "HOLD"]
RiskTier = Literal["LOW", "MEDIUM", "HIGH", "BLOCKED"]

DocType = Literal[
    "CONTRACTOR_LICENSE",
    "OSHA_300A",
    "EMR_LETTER",
    "SURETY_LETTER",
    "FINANCIAL_STATEMENT",
    "ACORD_25",
    "ENDORSEMENT",
    "LITIGATION_DISCLOSURE",
    "PROJECT_REFERENCES",
    "OTHER",
]

PillarName = Literal[
    "LICENSING",
    "SAFETY",
    "FINANCIAL_BONDING",
    "INSURANCE",
    "LITIGATION_EXPERIENCE",
]


# ── Stage 1: Ingest & Injection Scan ───────────────────────────────────

class TextSpan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str
    bbox: list[float] = Field(default_factory=list, description="[x0, y0, x1, y1]")
    font_size: float = 10.0
    color: int = 0
    render_mode: int = 0
    is_hidden: bool = False
    hidden_reason: str = ""


class TableBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    table_id: str
    rows: list[list[str]] = Field(default_factory=list)
    markdown: str = ""


class PageSpan(BaseModel):
    """Per-page parsed representation emitted by Stage 1."""
    model_config = ConfigDict(extra="ignore")
    doc_id: str
    filename: str
    page_no: int = Field(ge=1)
    text: str
    spans: list[TextSpan] = Field(default_factory=list)
    tables: list[TableBlock] = Field(default_factory=list)
    is_ocr: bool = False
    ocr_conf: float = 1.0
    sha256: str = ""
    doc_type: DocType = "OTHER"
    doc_types: list[DocType] = Field(default_factory=list)
    classification_score: float = 0.0
    width: float = 612.0
    height: float = 792.0


# ── Stage 2 & 3: Extraction, Citations & Verification ──────────────────

class Citation(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: Literal["PDF", "REGISTRY", "DERIVED"] = "PDF"
    doc_id: str = ""
    filename: str = ""
    page_no: int | str = 0
    quote: str = ""
    bbox: list[float] = Field(default_factory=list, description="[x0, y0, x1, y1] highlight rect")
    record_id: str = ""
    evidence_status: EvidenceStatus = "VERIFIED"


class VerificationFailure(BaseModel):
    model_config = ConfigDict(extra="ignore")
    field: str
    doc_id: str = ""
    claimed_page: int = 0
    claimed_value: Any = None
    claimed_quote: str = ""
    reason: str


class ExtractedField(BaseModel):
    """Raw output of Stage 2 LLM / deterministic extractor before grounding."""
    model_config = ConfigDict(extra="ignore")
    field: str
    value: Any = None
    quote: str = ""
    doc_id: str = ""
    page_no: int = 0
    llm_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    not_found: bool = False


class Fact(BaseModel):
    """Canonical fact in the Stage 4/5 fact store."""
    model_config = ConfigDict(extra="ignore")
    key: str
    value: Any = None
    evidence_status: EvidenceStatus = "MISSING"
    source: Literal["PDF", "REGISTRY", "DERIVED"] = "PDF"
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    is_ocr: bool = False
    ocr_conf: float = 1.0
    cross_doc_agreement: float = 0.5  # 1.0 agrees, 0.5 n/a, 0.0 conflict
    corroboration_score: float = 0.5  # 1.0 registry FOUND & agrees, 0.5 n/a, 0.0 conflict


# ── Stage 4: Registry Adapter Contract ─────────────────────────────────

class RegistryResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: Literal["FOUND", "NOT_FOUND", "UNAVAILABLE"]
    record: dict[str, Any] | None = None
    source_name: str = ""
    record_id: str = ""
    retrieved_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )


# ── Stage 5 & 6: Findings, RFIs, Handoff, Telemetry, Report ────────────

class Finding(BaseModel):
    model_config = ConfigDict(extra="ignore")
    finding_id: str
    rule_id: str
    pillar: str
    description: str
    status: PillarStatus
    severity: Literal["BLOCKING", "WARNING", "INFO"] = "INFO"
    field: str = ""
    actual_value: Any = None
    expected_rule: str = ""
    evidence_status: EvidenceStatus = "MISSING"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    citations: list[Citation] = Field(default_factory=list)
    policy_hash: str = ""
    rationale: str = ""


class RFI(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rule_id: str
    pillar: str = ""
    text: str
    priority: Literal["HIGH", "MEDIUM", "LOW"] = "MEDIUM"


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["cloud", "local"] = "cloud"
    cloud_model: str = "gemini-3.1-flash-lite"
    local_base_url: str = "http://localhost:11434/v1"
    local_model: str | None = None


class LocalConnectionStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")
    connected: bool
    status: Literal["CONNECTED", "NO_MODELS_LOADED", "NO_LOCAL_MODEL_CONNECTED"]
    base_url: str
    available_models: list[str] = Field(default_factory=list)
    selected_model: str | None = None
    message: str


class WebFinding(BaseModel):
    model_config = ConfigDict(extra="ignore")
    category: Literal[
        "DEBARMENT_EXCLUSION",
        "SAFETY_OSHA",
        "LICENSING_PUBLIC",
        "LITIGATION_FINANCIAL",
        "REPUTATION_NEWS",
    ]
    severity: Literal["CRITICAL", "WARNING", "INFO"]
    title: str
    summary: str
    source_url: str
    source_domain: str = ""
    source_tier: Literal["GOV_REGISTRY", "COURT_REGULATORY", "NEWS_INDUSTRY", "GENERAL_WEB"] = "GENERAL_WEB"
    published_date: str | None = None
    snippet_quote: str
    quote_verified: bool = False
    entity_match_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    entity_match_status: Literal["CONFIRMED_MATCH", "POSSIBLE_NAME_COLLISION", "UNVERIFIED"] = "UNVERIFIED"


class DeepAuditReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    status: Literal["COMPLETED", "DISABLED_LOCAL_MODE", "SKIPPED", "PARTIAL_RATE_LIMITED", "ERROR"] = "SKIPPED"
    provider_used: Literal["gemini_search", "ddgs", "none"] = "none"
    queries_executed: list[str] = Field(default_factory=list)
    findings: list[WebFinding] = Field(default_factory=list)
    name_collisions: list[WebFinding] = Field(default_factory=list)
    rejected_unverified_urls_count: int = 0
    advisory_rfis: list[str] = Field(default_factory=list)
    disclaimer: str = ""
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0


class TelemetryMeta(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["local", "cloud"] = "cloud"
    runtime_mode: Literal["local", "cloud"] = "cloud"
    model: str = "gemini-3.1-flash-lite"
    model_name: str = "gemini-3.1-flash-lite"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usd: float = 0.0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0
    web_search_enabled: bool = False
    policy_hash: str = ""
    packet_sha256: str = ""
    hardware: str = "cpu-local"
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )


class BidGateHandoff(BaseModel):
    """Structured handoff consumed by Amber / downstream bid-leveling agent."""
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "1.0"
    vendor_id: str
    eligible_for_award: bool
    risk_tier: RiskTier
    max_bondable_package_usd: float | None = None
    conditional_rfis: list[RFI] = Field(default_factory=list)
    blocking_findings: list[Finding] = Field(default_factory=list)
    policy_hash: str = ""
    report_ref: str = ""


class ProjectContext(BaseModel):
    model_config = ConfigDict(extra="ignore")
    package_value_usd: float = Field(4_500_000.0, gt=0)
    trade: str = "480V Switchgear & Distribution"
    mobilization_date: str = "2027-03-01"
    evaluation_date: str | None = None
    owner_name: str = "Ashburn Hyperscale Holdings LLC"
    locale: Literal["US", "INTL", "AUTO"] = "US"


class PrequalificationReport(BaseModel):
    """Canonical Stage 6 output."""
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "1.0"
    run_id: str
    version: int = 1
    prior_run_id: str | None = None
    vendor_id: str
    vendor_legal_name: str
    verdict: Verdict
    eligible_for_award: bool
    risk_tier: RiskTier
    pillar_status: dict[str, PillarStatus] = Field(default_factory=dict)
    findings: list[Finding] = Field(default_factory=list)
    missing_documents: list[str] = Field(default_factory=list)
    verification_failures: list[VerificationFailure] = Field(default_factory=list)
    integrity_findings: list[Finding] = Field(default_factory=list)
    rfis: list[RFI] = Field(default_factory=list)
    requires_human_review: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    handoff: BidGateHandoff
    telemetry: TelemetryMeta
    deep_audit: DeepAuditReport | None = None
    facts: list[Fact] = Field(default_factory=list, description="Cached verified facts for zero-LLM re-decision")


class PoolEvaluationReport(BaseModel):
    """Output of evaluate_vendor_pool MCP tool."""
    model_config = ConfigDict(extra="ignore")
    policy_id: str
    policy_hash: str
    reports: list[PrequalificationReport] = Field(default_factory=list)
    eligible_vendors: list[str] = Field(
        default_factory=list,
        description="Ordered by risk_tier (LOW < MEDIUM) then flag count; no price ranking",
    )
    disqualified_or_held: list[dict[str, Any]] = Field(default_factory=list)
    telemetry: TelemetryMeta
